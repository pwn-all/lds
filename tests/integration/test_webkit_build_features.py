"""The LDS WebKitGTK prefix (native/webkit/build.sh) on the real engine: its manifest, the libraries and
processes the runner loads from it, and its build features (WebRTC, Gamepad, speech synthesis, EME, device
orientation, orientation events, iOS CSS), each switched off unless a session asks for it (patch 0008,
webkit.BUILD_SWITCHES). The comparison of a session without parameters with the stock library is
test_webkit_runtime.py::test_webkit_without_parameters_matches_the_stock_library."""

import functools
import json
import shutil
import subprocess
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.devicelab import engines
from lds.runtime import webkit

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # the LDS prefix, else fail (stock) or skip (none)
REPO = Path(__file__).resolve().parents[2]
# What a prefix of the release build.sh builds has (lds-webkit.json "webkit_version"): Debian's package of WebKitGTK
# 2.54.5 with GStreamer's WebRTC and librice. Only stable releases are built.
BY_VERSION = {
    "2.54.5": {"lib": "libwebkit2gtk-4.1.so.0.24.8", "series": "native/webkit/patches",
               "source": {"tag": "webkitgtk-2.54.5"}, "bundled": ("librice 0.4.3", "libnice10"),
               "elements": {"libgstwebrtc.so", "libgstdtls.so", "libgstsrtp.so", "libgstsctp.so", "libgstnice.so"},
               "not_built": {"apple_pay_passkit", "web_authn", "libwebrtc"}},
}  # fmt: skip
# the Windows port's prefix (native/webkit/win/manifest.py): its DLLs, the bundled GStreamer's plugins and librice
WINDOWS = {"lib": "bin/WebKit2.dll", "bundled": ("gstreamer 1.", "librice 0.4.3"), "elements_dir": "gstreamer/lib/gstreamer-1.0",
           "elements": {"gstwebrtc.dll", "gstdtls.dll", "gstsrtp.dll", "gstsctp.dll", "gstnice.dll"},
           "cmake": ("-DUSE_GSTREAMER_WEBRTC=ON", "-DUSE_LIBRICE=ON", "-DENABLE_WEB_RTC=ON")}  # fmt: skip


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<!doctype html><meta charset=utf-8><title>lds</title><p>build features</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def url():
    """A page on 127.0.0.1: a secure context (the device orientation interfaces are [SecureContext]; about:blank of a
    WebView is not one)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()

# What a page sees of each build feature (keys of webkit.BUILD_SWITCHES).
SURFACES = """JSON.stringify({
  secure: isSecureContext,
  webrtc: typeof RTCPeerConnection === 'function' && typeof RTCSessionDescription === 'function',
  gamepad: typeof navigator.getGamepads === 'function' && typeof GamepadEvent === 'function',
  speech_synthesis: 'speechSynthesis' in window && typeof SpeechSynthesisUtterance === 'function',
  encrypted_media: typeof navigator.requestMediaKeySystemAccess === 'function' && typeof MediaKeys === 'function',
  device_orientation: typeof DeviceOrientationEvent === 'function' && typeof DeviceMotionEvent === 'function'
    && 'ondeviceorientation' in window && 'ondevicemotion' in window,
  orientation_events: 'orientation' in window && 'onorientationchange' in window
    && 'onorientationchange' in document.createElement('body'),
  text_autosizing: CSS.supports('-webkit-text-size-adjust', 'none'),
  overflow_scrolling_css: CSS.supports('-webkit-overflow-scrolling', 'touch'),
  touch_callout_css: CSS.supports('-webkit-touch-callout', 'none'),
  webgpu: 'gpu' in navigator && typeof GPUAdapter === 'function',
  legacy_encrypted_media: typeof WebKitMediaKeys === 'function',
  media_source_workers: typeof MediaSourceHandle === 'function',
})"""


# WebRTC runs only with a session's UDP relay (patch 0009): a port nothing listens on, the surface needs no traffic
NO_RELAY = 9


def surfaces(url: str, build_features=()) -> dict:
    relay = NO_RELAY if "webrtc" in build_features else None
    return json.loads(webkit.run({}, url, script=SURFACES, build_features=build_features, webrtc_relay=relay)["result"])


@needs_webkit
def test_the_prefix_is_verified_and_has_every_build_feature():
    """status() runs only on the prefix whose lds-webkit.json matches its library; the manifest names the source, the
    patch series (native/webkit/patches), the LDS options and what the GTK port cannot build, each with its reason,
    what it bundles."""
    where = webkit.prefix()
    info = webkit.build_info()
    assert where is not None and info and info["prefix"] == str(where), info
    want = BY_VERSION.get(info["webkit_version"])
    assert want, f"no expectations for WebKitGTK {info['webkit_version']} (BY_VERSION)"
    if webkit.MAC:
        return mac_prefix_is_verified(where, info, want)
    if webkit.WINDOWS:
        want = {**want, **WINDOWS}
    assert webkit.status() == ("ok", str(where / (want["lib"] if webkit.WINDOWS else f"lib/{want['lib']}")))
    assert want["source"].items() <= info["source"].items(), info["source"]
    series_dir = REPO / want["series"]
    # build.sh's own (no series patch declares them): Apple's ICU, the prefix's SwiftShader (lib/), its HarfBuzz
    built = {"apple_icu", "webgpu_swiftshader", "swiftshader_subgroups", "shader_arithmetic", "coretext_marks"}
    patch_features = set(webkit.PATCH_FEATURES) | (webkit.MANIFEST_FEATURES - built)  # LDS-Features lines
    assert set(info["features"]) - patch_features - built == set(webkit.BUILD_SWITCHES), info["features"]
    assert set(webkit.features()) >= set(webkit.BUILD_SWITCHES) | {"touch"}
    series = sorted(p.name for p in series_dir.glob("*.patch"))
    declared = {f for p in series_dir.glob("*.patch") if p.name in info["patches"]
                for ln in p.read_text(encoding="utf-8").splitlines() if ln.startswith("LDS-Features: ") for f in ln.split()[1:]}  # fmt: skip
    assert set(info["features"]) & patch_features == declared, info["features"]  # build.sh's copy
    unbuilt = [n for n in series if n not in info["patches"]]
    if unbuilt and info["patches"] == series[: len(info["patches"])]:  # written after this prefix was built
        pytest.skip(f"{where} was built before patches {', '.join(unbuilt)}: rebuild it")
    assert info["patches"] == series, info["patches"]
    not_built = set(info["not_built"])
    assert not_built >= want["not_built"] and ("libwebrtc" in not_built) == ("libwebrtc" in want["not_built"])
    assert all(len(why) > 40 for why in info["not_built"].values()), info["not_built"]
    data = json.loads((where / webkit.MANIFEST).read_text(encoding="utf-8"))
    assert all(any(b.startswith(name) for b in data["bundled"]) for name in want["bundled"]), data["bundled"]
    elements = {f.name for f in (where / want.get("elements_dir", "lib/gstreamer-1.0")).iterdir()}
    assert want["elements"] <= elements, elements
    cmake = data["flags"]["cmake"]
    if webkit.WINDOWS:  # CMakeCache.txt's switches; no install prefix, branding or compiler flags of build.sh's
        assert set(want["cmake"]) <= set(cmake), cmake
        return
    assert f"-DCMAKE_INSTALL_PREFIX={where}" in cmake and "-DPORT=GTK" in cmake, cmake
    assert "-O2" in data["flags"]["cxxflags"] and "-DNDEBUG" in data["flags"]["cppflags"], data["flags"]


def mac_prefix_is_verified(where: Path, info: dict, want: dict) -> None:
    """The Cocoa port's prefix (native/webkit/mac/manifest.py): its library is WebCore.framework's, the manifest names
    the series and the mac layer (native/webkit/mac/patches) as built, every feature LDS knows is either listed (checked
    on Cocoa) or in not_built with its reason, and it bundles SwiftShader, the Vulkan loader, ANGLE's Vulkan backend and
    Dawn (mac 0020, 0021); the GTK build's GStreamer elements and CMake flags have no Cocoa counterpart. The series'
    Skia-port and GStreamer patches are not in the Mac tree (native/webkit/README.md, macOS): a patch the manifest leaves
    out has every feature it declares in not_built."""
    data = json.loads((where / webkit.MANIFEST).read_text(encoding="utf-8"))
    assert webkit.status() == ("ok", str(where / data["lib"])) and data["platform"] == "macos", data["lib"]
    assert want["source"].items() <= info["source"].items(), info["source"]
    known = set(webkit.BUILD_SWITCHES) | set(webkit.FEATURE_MARKERS) | set(webkit.PATCH_FEATURES) | webkit.MANIFEST_FEATURES
    assert set(info["features"]) <= known and not set(info["features"]) & set(info["not_built"]), info["features"]
    assert known <= set(info["features"]) | set(info["not_built"]), known - set(info["features"]) - set(info["not_built"])
    assert all(len(why) > 40 for why in info["not_built"].values()), info["not_built"]
    mac_series = sorted(p.name for p in (REPO / "native/webkit/mac/patches").glob("*.patch"))
    assert [p["name"] for p in data["mac_patches"]] == mac_series, data["mac_patches"]
    series = {p.name: p for p in (REPO / "native/webkit/patches").glob("*.patch")}
    built = [p["name"] for p in data["patches"]]
    assert built == sorted(built) and set(built) <= set(series), built
    for name in sorted(set(series) - set(built)):
        declared = {f for ln in series[name].read_text(encoding="utf-8").splitlines() if ln.startswith("LDS-Features: ")
                    for f in ln.split()[1:]}  # fmt: skip
        assert declared <= set(info["not_built"]), (name, declared - set(info["not_built"]))
    assert all(any(b.startswith(n) for b in data["bundled"]) for n in ("SwiftShader", "Vulkan loader", "ANGLE", "Dawn"))


# Runs in the system python with the runner's environment: a WebView loads a page, then the UI process and its web
# process report the libraries they mapped and the typelib GI chose.
PROCESSES = textwrap.dedent("""
    import json, os, gi
    gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.1")
    from gi.repository import GLib, Gtk, WebKit2
    def maps(pid):
        with open(f"/proc/{pid}/maps") as f:
            return sorted({ln.split()[-1] for ln in f if "gtk-4.1.so" in ln or "libgstwebrtc" in ln})
    def children():
        out = {}
        for d in os.listdir("/proc"):
            try:
                with open(f"/proc/{d}/stat") as f:
                    if int(f.read().rsplit(")", 1)[1].split()[1]) == os.getpid():
                        out[os.readlink(f"/proc/{d}/exe")] = maps(d)
            except (OSError, ValueError, IndexError):
                pass
        return out
    win = Gtk.OffscreenWindow(); view = WebKit2.WebView(); win.add(view); win.show_all()
    def done(*a):
        if a[1] == WebKit2.LoadEvent.FINISHED:
            GLib.timeout_add(500, lambda: (print(json.dumps({"self": maps(os.getpid()), "children": children(),
                "typelib": gi.Repository.get_default().get_typelib_path("WebKit2")})), Gtk.main_quit()))
    view.connect("load-changed", done); view.load_html("<p>x</p>", None)
    GLib.timeout_add(20000, Gtk.main_quit); Gtk.main()
""")


@needs_webkit
def test_the_runner_and_its_web_process_load_the_prefix(monkeypatch):
    """LD_LIBRARY_PATH and GI_TYPELIB_PATH (webkit.runner_env): the runner maps the prefix's libwebkit2gtk and
    JavaScriptCore and uses its typelib; its web process is the prefix's WebKitWebProcess (the libexec path compiled
    into the library) and maps the same libraries, including the GStreamer WebRTC library installed into the prefix.
    Windows: the run's web process is the prefix's WebKitWebProcess.exe and maps its WebKit DLLs and its GStreamer."""
    where = webkit.prefix()
    assert where is not None
    if webkit.WINDOWS:
        return windows_web_process_maps_the_prefix(where, monkeypatch)
    if webkit.MAC:
        return mac_processes_map_the_prefix(where, monkeypatch)
    env = {**webkit.runner_env(where), "PATH": "/usr/bin:/bin"}
    r = subprocess.run(["xvfb-run", "-a", webkit.SYS_PY, "-c", PROCESSES], capture_output=True, text=True,
                       timeout=60, env=env)  # fmt: skip
    out = json.loads(r.stdout.strip().splitlines()[-1])
    lib = str(where / "lib")
    assert out["typelib"].startswith(f"{lib}/girepository-1.0/"), out
    assert out["self"] and all(m.startswith(lib) for m in out["self"]), out["self"]
    web = {exe: m for exe, m in out["children"].items() if exe.endswith("/WebKitWebProcess")}
    assert list(web) == [f"{where}/libexec/webkit2gtk-4.1/WebKitWebProcess"], out["children"]
    mapped = next(iter(web.values()))
    assert {m.rsplit("/", 1)[1].split(".so")[0] for m in mapped} >= {"libwebkit2gtk-4.1", "libjavascriptcoregtk-4.1"}
    assert all(m.startswith(lib) for m in mapped), mapped


def mac_processes_map_the_prefix(where: Path, monkeypatch) -> None:
    """The Cocoa port: the run's WebContent, Networking and GPU processes (XPC services, children of launchd, found by
    the run's mark in their __XPC_ environment) are the prefix's own executables and map its WebCore, never the
    system's (/System/Library/Frameworks)."""
    import contextlib
    import time
    import uuid

    import psutil

    mark = uuid.uuid4().hex
    monkeypatch.setenv("LDS_TEST_RUN", mark)  # LDS_* reach WebKit's processes as __XPC_ variables
    seen: dict[str, list[str]] = {}

    def look() -> None:
        time.sleep(3)  # loaded and waiting in the page
        for p in psutil.process_iter(["name"]):
            with contextlib.suppress(psutil.Error):
                if (p.info["name"] or "").startswith("com.apple.WebKit.") and p.environ().get("LDS_TEST_RUN") == mark:
                    lsof = subprocess.run(["lsof", "-p", str(p.pid), "-Fn"], capture_output=True, text=True).stdout
                    seen[p.exe()] = [ln[1:] for ln in lsof.splitlines() if ln.startswith("n") and "WebCore" in ln]

    watch = threading.Thread(target=look)
    watch.start()
    webkit.run({}, "about:blank", action="call_async", script="await new Promise((r) => setTimeout(r, 5000))")
    watch.join()
    kinds = {Path(exe).name.split(".")[3] for exe in seen}
    assert kinds >= {"WebContent", "Networking"}, seen
    assert all(exe.startswith(f"{where}/Frameworks/") for exe in seen), seen
    webcore = str(where / "Frameworks/WebCore.framework/Versions/A/WebCore")
    assert all(maps == [webcore] for maps in seen.values()), seen


def windows_web_process_maps_the_prefix(where: Path, monkeypatch) -> None:
    import contextlib
    import time
    import uuid

    import psutil

    mark = uuid.uuid4().hex
    monkeypatch.setenv("LDS_TEST_RUN", mark)  # inherited by this run's processes only
    seen: dict[str, list[str]] = {}

    def look() -> None:
        time.sleep(3)  # loaded and waiting in the page
        for p in psutil.process_iter(["name"]):
            with contextlib.suppress(psutil.Error):
                if p.info["name"] == "WebKitWebProcess.exe" and p.environ().get("LDS_TEST_RUN") == mark:
                    seen[p.exe()] = [m.path for m in p.memory_maps()]

    watch = threading.Thread(target=look)
    watch.start()
    webkit.run({}, "about:blank", action="call_async", script="await new Promise((r) => setTimeout(r, 5000))")
    watch.join()
    assert [e.lower() for e in seen] == [str(where / "bin" / "WebKitWebProcess.exe").lower()], seen
    maps = [Path(m) for m in next(iter(seen.values()))]
    ours = [m for m in maps if m.name.lower().startswith(("webkit2", "javascriptcore", "webcore", "gstreamer-1.0"))]
    assert {m.name.lower() for m in ours} >= {"webkit2.dll", "javascriptcore.dll", "gstreamer-1.0-0.dll"}, ours
    assert all(str(m).lower().startswith(str(where).lower()) for m in ours), ours


@needs_webkit
def test_build_features_are_off_unless_asked_and_each_switch_shows_its_own(url):
    """Without build features a session shows none of them (the stock package's surface); each one asked for shows
    exactly its own surface: the switches are independent. Media sources in workers are a Safari session's (patch 0247):
    test_webkit_interfaces.py."""
    off = surfaces(url)
    assert off.pop("secure") is True, off  # the device orientation interfaces are [SecureContext]
    assert off == dict.fromkeys(webkit.BUILD_SWITCHES, False), off
    # the Cocoa port's not_built (encrypted media: this Mac's FairPlay) are never shown (test_the_prefix_is_verified...)
    for name in [n for n in webkit.BUILD_SWITCHES if n in webkit.features()] if webkit.MAC else webkit.BUILD_SWITCHES:
        seen = surfaces(url, {name})
        seen.pop("secure")
        assert seen == {k: k == name != "media_source_workers" for k in webkit.BUILD_SWITCHES}, (name, seen)


# The features at work, all switched on: what each compiled-in backend gives on this host (no audio device, no
# gamepad, no CDM), so the device features start from facts.
BEHAVIOUR = """
  const out = {};
  out.voices = await new Promise((done) => {
    const now = speechSynthesis.getVoices();
    if (now.length) return done(now.map((v) => v.name));
    speechSynthesis.onvoiceschanged = () => done(speechSynthesis.getVoices().map((v) => v.name));
    setTimeout(() => done(speechSynthesis.getVoices().map((v) => v.name)), 3000);
  });
  out.gamepads = Array.from(navigator.getGamepads()).filter(Boolean).length;
  out.orientation = window.orientation;
  const e = document.createEvent('DeviceOrientationEvent');  // WebKit's has no constructor (Safari's neither)
  e.initDeviceOrientationEvent('deviceorientation', false, false, 10, 20, 30, true);
  out.deviceOrientation = [e.alpha, e.beta, e.gamma, e.absolute, 'webkitCompassHeading' in e,
    typeof DeviceOrientationEvent.requestPermission];
  out.clearkey = typeof navigator.requestMediaKeySystemAccess !== 'function' ? 'absent' : await Promise.race([
    navigator.requestMediaKeySystemAccess('org.w3.clearkey', [{initDataTypes:
    ['cenc'], videoCapabilities: [{contentType: 'video/mp4; codecs="avc1.42E01E"'}]}]).then(() => 'granted',
    (err) => err.name), new Promise((done) => setTimeout(() => done('pending'), 3000))]);
  const el = document.body.appendChild(document.createElement('div'));
  el.style.cssText = '-webkit-touch-callout: none; -webkit-overflow-scrolling: touch; -webkit-text-size-adjust: none';
  const cs = getComputedStyle(el);
  out.css = [cs.webkitTouchCallout, cs.webkitOverflowScrolling, cs.webkitTextSizeAdjust];
  try {
    new RTCPeerConnection().close();
    out.webrtc = 'created';
  } catch (err) { out.webrtc = err.name + ': ' + err.message; }
  return JSON.stringify(out);
"""


@needs_webkit
def test_build_features_work_on_the_engine(url):
    """Switched on, each feature is WebKit's own implementation, with what this host gives it: Flite's four en-US
    voices (kal the default), an empty gamepad list (no pad), window.orientation 0 (WebKitGTK's portrait), the W3C
    DeviceOrientationEvent (absolute; not iOS's webkitCompassHeading shape, no requestPermission), the iOS
    CSS properties computed; requestMediaKeySystemAccess rejects with NotSupportedError in the runner's real window
    (SD4; under the earlier offscreen window it never settled) and WebKitGTK registers no CDM without Thunder (SD11);
    an RTCPeerConnection is created (GStreamer's webrtcbin from the prefix, WebKit's librice ICE agent: SD2,
    test_webkit_webrtc.py). These are facts for the follow-up items, not device values."""
    # the Cocoa port's not_built stay off (encrypted media: this Mac's FairPlay)
    features = set(webkit.BUILD_SWITCHES) & set(webkit.features()) if webkit.MAC else set(webkit.BUILD_SWITCHES)
    r = webkit.run({}, url, action="call_async", script=BEHAVIOUR, timeout_ms=30000, build_features=features,
                   webrtc_relay=NO_RELAY)  # fmt: skip
    out = json.loads(r["result"])
    if webkit.MAC:  # mac 0015: the device's voices or none, never this Mac's; mac 0023: no pad of this Mac's
        assert out["voices"] == [] and out["clearkey"] == "absent", out
    else:
        assert out["voices"] == ["kal", "slt", "rms", "awb"], out
        assert out["clearkey"] == "NotSupportedError", out
    assert out["gamepads"] == 0 and out["orientation"] == 0, out
    assert out["deviceOrientation"] == [10, 20, 30, True, False, "undefined"], out
    assert out["css"] == ["none", "touch", "none"], out
    assert out["webrtc"] == "created", out


@needs_webkit
def test_safari_has_no_gpc_key_without_gpc(url):
    """Patch 0050 (upstream's EnabledBySetting=GlobalPrivacyControlEnabled, WebKit 626): Safari without Global Privacy
    Control has no navigator.globalPrivacyControl (Safari 27.2 on a Mac and an iPhone); 2.54.3 had it."""
    info = webkit.build_info() or {}
    if "0050-lds-gpc-key.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0050: rebuild it")
    script = "JSON.stringify(['globalPrivacyControl' in navigator, 'userAgent' in navigator])"
    assert json.loads(webkit.run({}, url, script=script)["result"]) == [False, True]


@needs_webkit
def test_chrome_for_ios_page_world_globals(url):
    """Patch 0051: with LDS_CRIOS_SCRIPTS, Chrome for iOS's once-wrapped scripts in the page world
    before the page's own: _injected_<id> true and non-deletable (a var), window.__gCrWeb a CrWeb with a 128-bit
    frameId and the crweb API, the module's global gcrweb; window.webkit.messageHandlers from the stock handlers the
    runner registers; nothing of it without the parameter."""
    info = webkit.build_info() or {}
    if "0051-lds-crios-globals.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0051: rebuild it")
    script = """JSON.stringify({gcrweb: typeof __gCrWeb, id: /^[0-9a-f]{32}$/.test(__gCrWeb.getFrameId()),
      same: __gCrWeb.callFunctionInGcrWeb('crweb', 'getFrameId', []) === __gCrWeb.frameId,
      module: Object.keys(gcrweb), own: Object.keys(__gCrWeb), markers: [_injected_gcrweb, _injected_navigation],
      fixed: !Object.getOwnPropertyDescriptor(window, '_injected_gcrweb').configurable,
      handlers: typeof window.webkit?.messageHandlers?.FrameBecameAvailable?.postMessage})"""
    device = {"crios_scripts": ["gcrweb", "setup_frame", "navigation"]}
    out = json.loads(webkit.run({}, url, script=script, device=device)["result"])
    assert out == {"gcrweb": "object", "id": True, "same": True, "module": ["CrWebApi", "gCrWeb", "setRegisterCallback"],
                   "own": ["registeredApis", "frameId", "registerFrameCallback"], "markers": [True, True],
                   "fixed": True, "handlers": "function"}, out  # fmt: skip
    bare = "JSON.stringify(['__gCrWeb' in window, 'gcrweb' in window, 'webkit' in window])"
    assert json.loads(webkit.run({}, url, script=bare)["result"]) == [False, False, False]


@needs_webkit
def test_a_tab_on_ios_is_denied_notifications(url):
    """Patch 0251: a page on an iPhone or iPad reads "denied", as only a home-screen app may ask there; on a Mac a denial
    the page has not asked for reads "prompt", as in Safari."""
    if "0251-lds-ios-notifications.patch" not in (webkit.build_info() or {}).get("patches", []):
        pytest.skip("this prefix was built before patch 0251: rebuild it")
    script = """const states = []; for (const name of ['notifications', 'push', 'geolocation'])
      states.push((await navigator.permissions.query({name})).state); return JSON.stringify(states);"""
    for platform, state in (("iphone", "denied"), ("ipad", "denied"), ("mac", "prompt")):
        out = webkit.run({}, url, action="call_async", script=script, device={"safari_platform": platform},
                         permissions={"notifications": "denied", "push": "denied"})  # fmt: skip
        assert json.loads(out["result"]) == [state, state, "prompt"], platform


@needs_webkit
def test_chrome_for_ios_scripts_run_where_its_user_scripts_do(url):
    """Patch 0051: a frame has the scripts Chrome gives every frame, only the page the others; each document registers at
    its end (window.webkit its own property), also in a window that ran scripts before."""
    info = webkit.build_info() or {}
    if "0051-lds-crios-globals.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0051: rebuild it")
    script = """const ids = ['gcrweb', 'navigation', 'scroll_helper', 'choose_file', 'setup_frame'];
      const seen = (w) => ({ids: ids.filter((id) => w['_injected_' + id] === true).join(), own: Object.hasOwn(w, 'webkit'),
        handlers: typeof w.webkit?.messageHandlers?.FrameBecameAvailable?.postMessage});
      const f = document.createElement('iframe'); document.body.append(f);
      const out = {page: seen(window), blank: seen(f.contentWindow)};
      const go = (src) => new Promise((done) => { f.onload = () => done(seen(f.contentWindow)); f.src = src; });
      out.loaded = await go(location.pathname + '?1'); out.again = await go(location.pathname + '?2');
      return JSON.stringify(out);"""
    device = {"crios_scripts": ["choose_file", "gcrweb", "navigation", "scroll_helper", "setup_frame"]}
    out = json.loads(webkit.run({}, url, action="call_async", script=script, device=device)["result"])
    frame = {"ids": "gcrweb,choose_file,setup_frame", "own": True, "handlers": "function"}
    assert out == {"page": {**frame, "ids": "gcrweb,navigation,scroll_helper,choose_file,setup_frame"},
                   "blank": frame, "loaded": frame, "again": frame}, out  # fmt: skip


@needs_webkit
def test_an_apple_devices_api_switches_and_audio_gesture(url):
    """KEY_FEATURES' stock switches follow the device's global names
    (an iPhone: no element fullscreen, pointer lock, CloseWatcher or Temporal; WebTransport, navigator.share and OPFS
    handles), and an AudioContext a page creates without a gesture stays suspended, as in Safari (outputLatency 0).
    The runner's evaluate is a user gesture with a few seconds' transient activation: the context is made later."""
    names = {"window": ["WebTransport", "FileSystemHandle", "FileSystemWritableFileStream"],
             "navigator": ["share", "canShare"], "document": ["title"]}  # fmt: skip
    own = {f: n in names.get(o, ()) for o, n, f in webkit.KEY_FEATURES}
    script = """const out = {fs: 'fullscreenEnabled' in document, pl: 'exitPointerLock' in document,
      cw: typeof CloseWatcher, t: typeof Temporal, wt: typeof WebTransport, share: typeof navigator.share,
      write: typeof window.FileSystemFileHandle?.prototype?.createWritable};
    await new Promise(r => setTimeout(r, 7000));
    const ac = new AudioContext(); await new Promise(r => setTimeout(r, 500));
    out.audio = ac.state; ac.close(); return JSON.stringify(out);"""
    res = webkit.run({}, url, action="call_async", script=script, device={"key_features": own, "audio_gesture": True})
    # WebTransport where the port has a session: Cocoa's Network.framework, LDS's own on Linux; Windows' stub stays off
    assert json.loads(res["result"]) == {"fs": False, "pl": False, "cw": "undefined", "t": "undefined",
                                         "wt": "undefined" if webkit.WINDOWS else "function", "share": "function",
                                         "write": "function", "audio": "suspended"}  # fmt: skip
    stock = json.loads(webkit.run({}, url, action="call_async", script=script)["result"])
    # the control: the port's defaults (GTK's audio depends on this host's sink: a Device Lab session's ran at once);
    # the Cocoa port's are Safari on macOS's, navigator.share among them
    if webkit.MAC:
        assert (stock["share"], stock["cw"], stock["t"]) == ("function", "function", "object"), stock
    else:
        assert (stock["share"], stock["wt"], stock["cw"]) == ("undefined", "undefined", "function"), stock


@needs_webkit
def test_safari_display_mode_is_browser(url):
    """Patch 0053: (display-mode: browser) in a Safari session, as in Safari outside an installed
    web app; no mode at all without LDS_APPLE_CSS (the stock package has no display-mode)."""
    info = webkit.build_info() or {}
    if "0053-lds-display-mode.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0053: rebuild it")
    script = ("JSON.stringify(['browser', 'standalone', 'minimal-ui', 'fullscreen']"
              ".filter(m => matchMedia(`(display-mode: ${m})`).matches))")
    assert json.loads(webkit.run({}, url, script=script, device={"apple_css": "mac"})["result"]) == ["browser"]
    # the Windows and Cocoa ports build web app manifests (APPLICATION_MANIFEST): WebKit's own answer, Safari's on macOS
    stock = ["browser"] if webkit.WINDOWS or webkit.MAC else []
    assert json.loads(webkit.run({}, url, script=script)["result"]) == stock


@needs_webkit
def test_the_js_stack_is_the_devices(url):
    """JSC's maxPerThreadStackUsage (a stock option) from the device's recursion depth: an iPhone's 9271 frames
    where the library's default 5 MB gives about 53228."""
    script = ("let depth = 0; const dive = () => (depth++, 1 + dive()); try { dive(); } catch (e) {} "
              "return JSON.stringify(depth);")  # fmt: skip
    phone = json.loads(webkit.run({}, url, action="call_async", script=script,
                                  device={"js_stack_bytes": (9271 + engines.JSC_RESERVED_FRAMES) * 96})["result"])  # fmt: skip
    stock = json.loads(webkit.run({}, url, action="call_async", script=script)["result"])
    assert abs(phone - 9271) <= 3 and stock > 50000, (phone, stock)


@needs_webkit
def test_safari_media_type_names_and_case(url):
    """Patch 0054: MIME types without case (application/x-mpegURL as its lowercase form) and the names
    Safari answers for elements this host has (audio/basic: mu-law; audio/3gpp: the 3GP demuxer), each only where
    the device lists it (0033)."""
    info = webkit.build_info() or {}
    if "0054-lds-mime-case.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0054")
    script = ("JSON.stringify(['application/x-mpegURL', 'application/vnd.apple.mpegurl', 'audio/basic', 'audio/3gpp']"
              ".map(t => document.createElement('video').canPlayType(t)))")
    types = "application/vnd.apple.mpegurl:avc1 application/x-mpegurl:avc1 audio/basic audio/3gpp:mp4a.40"
    got = json.loads(webkit.run({}, url, script=script, device={"media_types": types, "hls": True})["result"])
    assert got[0] == got[1] == "maybe" and got[2] == "maybe", got


# patch 0106's containers: (type, file, ffmpeg's arguments after the test sources) as a Mac's Safari's MediaSource takes them
MSE_FILES = [("video/quicktime", "v.mov", ["-f", "mov"]), ("video/3gpp", "v.3gp", ["-f", "3gp"]),
             ("video/mp2t", "v.ts", ["-f", "mpegts"]), ('audio/ogg; codecs="opus"', "a.ogg", ["-vn", "-c:a", "libopus", "-f", "ogg"]),
             ("audio/aacp", "a.aac", ["-vn", "-f", "adts"]), ("audio/aac", "a.aac", ["-vn", "-f", "adts"])]  # fmt: skip


@needs_webkit
def test_a_macs_mediasource_containers_append_and_play(tmp_path):
    """Patch 0106: with 0104's LDS_MEDIA_SOURCE_TYPES naming them, MediaSource answers a Mac's Safari's
    QuickTime, 3GPP, MPEG-TS, Ogg and AAC+, and a SourceBuffer of each demuxes and plays what it is given (ffmpeg's
    files); audio/aac takes ADTS (MSE's byte stream format for it), which WebKit's qtdemux refused; without the list
    MediaSource answers QuickTime no."""
    info = webkit.build_info() or {}
    if "0106-lds-media-source-containers.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0106")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg makes the media files")
    src = ["-f", "lavfi", "-i", "testsrc=size=64x48:rate=25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    enc = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-t", "2",
           "-movflags", "frag_keyframe+empty_moov+default_base_moof"]  # fmt: skip
    for _, name, fmt in MSE_FILES:
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *src, *enc, *fmt, str(tmp_path / name)], check=True)
    (tmp_path / "index.html").write_text("<!doctype html><title>mse</title>")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cases = [c[:2] for c in MSE_FILES] + [("Video/QuickTime", "v.mov"), ("Audio/AAC", "a.aac")]
    script = "const C = " + json.dumps(cases) + """, out = [];
      for (const [type, file] of C) {
        const r = {type, supported: MediaSource.isTypeSupported(type)}, v = document.createElement('video'), ms = new MediaSource();
        v.muted = true; document.body.append(v); v.src = URL.createObjectURL(ms);
        await new Promise((res) => ms.addEventListener('sourceopen', res, {once: true}));
        try {
          const sb = ms.addSourceBuffer(type), data = await (await fetch(file)).arrayBuffer();
          r.mode = sb.mode;
          r.append = await new Promise((res) => { sb.onupdateend = () => res('updateend'); sb.onerror = () => res('error'); sb.appendBuffer(data); });
          r.end = sb.buffered.length ? sb.buffered.end(0) : 0; r.tracks = v.audioTracks.length + v.videoTracks.length;
          ms.endOfStream(); await v.play(); await new Promise((res) => setTimeout(res, 800)); r.played = v.currentTime > 0.3;
        } catch (e) { r.error = e.name; }
        v.remove(); out.push(r);
      }
      return JSON.stringify(out);"""
    sourced = "video/quicktime video/3gpp video/mp2t audio/ogg:opus audio/aacp audio/aac"
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        got = json.loads(webkit.run({}, url, action="call_async", script=script, timeout_ms=120000,
                                    device={"media_types": sourced, "media_source_types": sourced})["result"])  # fmt: skip
        stock = json.loads(webkit.run({}, url, script="JSON.stringify(MediaSource.isTypeSupported('video/quicktime'))")["result"])
    finally:
        server.shutdown()
        server.server_close()
    assert [r["type"] for r in got] == [mime for mime, _ in cases]
    for r in got:
        assert r["supported"] and r.get("append") == "updateend" and r["end"] > 1.5 and r["tracks"] and r["played"], r
        if r["type"].lower() == "audio/aac":
            assert r["mode"] == "sequence"
    assert stock is False


@needs_webkit
def test_safari_finds_a_face_by_its_full_name(url):
    """Patch 0055: CoreText finds a face by its full name ("Noto Sans Bold", a face of the session set's
    Noto Sans: the profile's set, as a session without one has macOS's preset, which shows no family of this host); in
    a Safari session the family lookup's miss falls back to fontconfig's full names; elsewhere such a name stays a miss
    (the fallback). The Cocoa port is CoreText: every session finds a face by its full name, a face of the set's
    families only (mac 0012: Georgia Bold, outside the set (Helvetica is Safari's sans-serif, in it), stays a miss)."""
    info = webkit.build_info() or {}
    if "0055-lds-font-full-name.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0055")
    # a family of this host with a bold face (Noto Sans here, Verdana on Windows, Arial on macOS)
    family = "Verdana" if webkit.WINDOWS else "Arial" if webkit.MAC else "Noto Sans"
    script = """const c = document.createElement('canvas').getContext('2d'); const w = f => { c.font = f; return c.measureText('Hamburgefonstiv').width; };
      return JSON.stringify([w('16px "FAMILY Bold", monospace'), w('bold 16px "FAMILY"'), w('16px monospace'),
        w('16px "Georgia Bold", monospace')]);""".replace("FAMILY", family)
    env = {"fonts": {"families": [family], "aliases": {}}}
    apple = json.loads(webkit.run(env, url, action="call_async", script=script, device={"apple_css": "mac"})["result"])
    stock = json.loads(webkit.run(env, url, action="call_async", script=script)["result"])
    assert apple[0] == apple[1] != apple[2], apple  # the bold face itself
    if webkit.MAC:  # CoreText's own lookup in every session, as Safari's (mac 0012: a face of the set's families only)
        assert stock[0] == stock[1] and apple[3] == stock[3] == stock[2], (apple, stock)
    else:
        assert stock[0] == stock[2], stock  # no full names: the fallback family
