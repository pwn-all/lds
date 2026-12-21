# mypy: ignore-errors
"""WebKit runner for the Cocoa port (the LDS WebKit for macOS, native/webkit/mac): runner.py's request and answers on a
WKWebView of the prefix's WebKit.framework, through PyObjC (pyobjc-framework-WebKit) under LDS's own Python.

The caller starts it with DYLD_FRAMEWORK_PATH (and __XPC_DYLD_FRAMEWORK_PATH) at the prefix's Frameworks directory, so
this process and WebKit's XPC services (WebContent, Networking, GPU) load the prefix's frameworks, never the system's; a
SIP-protected launcher (/usr/bin/timeout, /usr/bin/env) strips those variables, and the runner refuses a run whose
WebKit is not the prefix's. XPC services start without their client's environment: the caller gives the runner its
LDS_*, JSC_*, VK_* and TZ variables also as __XPC_<name> (xpc_environment; libxpc passes those on with the prefix
removed, reading them when the runner starts), so the web process reads the patches' parameters as WebKitGTK's
inherits them (and the GPU process its Vulkan loader's, mac 0020); a run without them is refused.

Request: runner.py's, plus "frameworks" (the prefix's Frameworks directory; else LDS_WEBKIT_FRAMEWORKS). Answers:
runner.py's one JSON line ({"ok": true, "result": ...}, {"ok": true, "png_base64": ...}, {"ok": false, "error": ...};
{"ok": false, "lib": ..., "missing": [...]} for a library without the request's "markers").

Applied on Cocoa: the patches' parameters (environment), user_agent (customUserAgent), languages (navigator.language,
Accept-Language and Intl's default locale: the stock override WebKitGTK's preferred languages are, through the C SPI
Playwright uses), the timezone (TZ in the web process), the device's pixel ratio (the stock _overrideDeviceScaleFactor),
the window (the view at the inner size; outerWidth/outerHeight the outer one, through the stock window-frame delegate
call), "switches" (WebKit feature switches by key), "settings" (the standard and monospace families and sizes; the other
generic families stay WebKit's Cocoa defaults, Safari's), "proxy" with "bypass" (the data store's proxy configuration:
Network.framework's SOCKS5 or HTTP CONNECT proxy, names resolved by the proxy; the hosts it never proxies, loopback
and link-local ones, are refused by a content rule list except "bypass": LOCAL_HOSTS), "trust" (per host, exactly the
leaf certificate allowed; any other certificate WebKit would not take fails; "trust_proxy" as runner.py's),
"permissions"
(navigator.permissions.query's answers and the camera, microphone and geolocation requests: granted, denied, or a
prompt nobody answers), env.geolocation (the position a granted request gets: the C geolocation provider, never this
Mac's Core Location), "mock_capture" (the stock mock capture devices, which 0039/0056 name, and navigator.mediaDevices
only with them), the audio autoplay policy (RequiresUserGestureForAudioPlayback: the configuration's media types too,
which WKWebView copies over the preference) and "message_handlers"
(window.webkit.messageHandlers, posts ignored). LDS_SCREEN_SIZE is the device's screen (mac/0011) and
LDS_FONT_FAMILIES its closed font set (mac/0012), from the caller. "serve" is runner.py's live session: navigate,
reload, evaluate, screenshot, frames; mouse buttons and keys go to the view as AppKit events, touches as the device's
touch screen gives them (mac 0022, 0024; Live makes a touch device's mouse and wheel its finger); no wheel yet.
"cpu_rate" (lds.platform.cpu_quota): a SIGSTOP/SIGCONT duty cycle of the run's XPC services (cap_cpu); not here:
"cgroup" (Linux's): a request with one is refused, never run without it.
A screenshot is the visible view at CSS pixels, the whole document with "full_page". A failed load (a refused
certificate) runs the script on what the view shows, as runner.py's; a web process that ends, ends the run with
runner.py's reason ("web process crashed: crashed", from WebKit's termination reason).
`runner_mac.py --probe MARKER...` prints runner.py's probe ({"lib": ..., "missing": [...]}) for the frameworks this
process loads."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import json
import os
import queue
import re
import signal
import sys
import threading
import time
from pathlib import Path

UNSUPPORTED = ("cgroup",)  # refused rather than run without it (see the docstring): Linux's
DUTY_PERIOD = 0.01  # s: each 10 ms the run's WebKit processes run 1/rate of it (cap_cpu), as runner_win's
# the binaries the markers are looked for in: the patches' strings sit in WebCore, WebKit and JavaScriptCore, and
# ANGLE's own (0018's limits, 0019's translated source) in libANGLE-shared, which GTK links into its library
BINARIES = ("WebCore.framework/Versions/A/WebCore", "WebKit.framework/Versions/A/WebKit",
            "JavaScriptCore.framework/Versions/A/JavaScriptCore", "libANGLE-shared.dylib")  # fmt: skip
PERMISSION = {"granted": 1, "denied": 2}  # WKPermissionDecision (0: prompt)
AUDIO_GESTURE = "RequiresUserGestureForAudioPlayback"  # lds.runtime.webkit.AUDIO_GESTURE
# _WKProcessTerminationReason -> runner.py's reasons (WebKitGTK's WebKitWebProcessTerminationReason nicks)
TERMINATION = {0: "exceeded-memory-limit", 1: "exceeded-cpu-limit", 2: "terminated-by-api", 3: "crashed", 4: "crashed"}


def answer(out: dict) -> None:
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def loaded_image(suffix: str) -> str | None:
    """The path of the image this process loaded whose path ends with `suffix` (dyld's list)."""
    dyld = ctypes.CDLL(None)
    dyld._dyld_get_image_name.restype = ctypes.c_char_p
    for i in range(dyld._dyld_image_count()):
        name = (dyld._dyld_get_image_name(i) or b"").decode(errors="replace")
        if name.endswith(suffix):
            return name
    return None


def patch_check(frameworks: Path, markers) -> tuple[str, list[str]]:
    """(the WebCore this process loaded, the markers missing from the prefix's binaries): a stock WebKit is refused,
    and so is a run whose loaded WebCore is not the prefix's (its frameworks are read on every run)."""
    import WebKit  # noqa: F401 - loads WebKit.framework and WebCore

    lib = loaded_image("/" + BINARIES[0]) or "(no WebCore loaded)"
    if Path(lib).resolve() != (frameworks / BINARIES[0]).resolve():
        return lib, list(markers)
    data = b"".join((frameworks / b).read_bytes() for b in BINARIES if (frameworks / b).is_file())
    return lib, [m for m in markers if m.encode() + b"\0" not in data]


def xpc_environment(env) -> dict[str, str]:
    """The variables WebKit's processes read, as libxpc gives them to an XPC service (__XPC_<name>)."""
    keep = ("DYLD_FRAMEWORK_PATH", "DYLD_LIBRARY_PATH", "TZ")  # VK_*: the GPU process's Vulkan loader (mac 0020)
    return {f"__XPC_{k}": v for k, v in env.items() if k.startswith(("LDS_", "JSC_", "VK_")) or k in keep}


# Hosts Network.framework never sends to the data store's proxy (measured on macOS 27.2: it reached them directly, a
# page saw this Mac's own loopback services and link-local addresses, cloud metadata among them); every other name goes
# to the proxy, a *.localhost one too. WebKit's content blocker regular expressions have no alternation: a rule a host.
LOCAL_HOSTS = (r"localhost[:/]", r"127\.", r"0\.0\.0\.0[:/]", r"169\.254\.", r"\[::1?\]", r"\[::ffff:",
               r"\[fe[89ab][0-9a-f]:")  # fmt: skip
URL_START = r"^[a-z][-a-z0-9+.]*://([^/@]*@)?"  # a canonical URL's scheme and user info, up to its host


def local_rules(bypass) -> list:
    """Content blocker rules refusing every load of LOCAL_HOSTS (a session's proxy refuses local destinations: here they
    would never reach it) except the "host:port" entries of `bypass`, LDS's own loopback pages."""
    rules = [{"trigger": {"url-filter": URL_START + host}, "action": {"type": "block"}} for host in LOCAL_HOSTS]
    for entry in bypass:
        host, _, port = str(entry).rpartition(":")
        if host and port.isdigit():
            rules.append({"trigger": {"url-filter": f"{URL_START}{re.escape(host)}:{port}/"},
                          "action": {"type": "ignore-previous-rules"}})  # fmt: skip
    return rules


def run_pids(mark: str) -> list[int]:
    """WebKit's XPC services of the run whose LDS_RUN_MARK is `mark` (WebContent, GPU, Networking: launchd's
    children, which get the mark as an __XPC_ variable)."""
    import psutil

    found = []
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").startswith("com.apple.WebKit.") and p.environ().get("LDS_RUN_MARK") == mark:
                found.append(p.pid)
        except psutil.Error:
            continue
    return found


def resume(pids) -> None:
    for pid in pids:
        with contextlib.suppress(OSError):  # exited meanwhile
            os.kill(pid, signal.SIGCONT)


def duty_cycle(rate: float, pids, stop: threading.Event | None = None, period: float = DUTY_PERIOD) -> None:
    """runner_win's duty cycle with signals: until `stop`, the processes `pids()` lists (looked up again every
    quarter second) run period/rate of each period and are stopped (SIGSTOP) for the rest; every stop is continued."""
    held: list[int] = []
    run, looked, due = period / rate, 0.0, time.perf_counter()
    while not (stop and stop.is_set()):
        if due - looked >= 0.25:
            held, looked = pids(), due
        due += run
        time.sleep(max(0.0, due - time.perf_counter()))
        stopped = []
        try:
            for pid in held:
                try:
                    os.kill(pid, signal.SIGSTOP)
                    stopped.append(pid)
                except OSError:
                    pass
            due += period - run
            time.sleep(max(0.0, due - time.perf_counter()))
        finally:
            resume(stopped)


def cap_cpu(cpu_rate: float | None) -> threading.Event | None:
    """`cpu_rate` (lds.platform.cpu_quota, above 1): the run's WebKit processes (run_pids of this runner's
    LDS_RUN_MARK) run 1/rate of every 10 ms, as runner_win's job (macOS has no cgroup or job object). The returned
    event stops it; the backend continues any process a killed runner left stopped (webkit.run)."""
    mark = os.environ.get("LDS_RUN_MARK")
    if not cpu_rate or cpu_rate <= 1:
        return None
    if not mark:
        raise RuntimeError("no LDS_RUN_MARK: the run's WebKit processes cannot be told from others'")
    stop = threading.Event()
    threading.Thread(target=duty_cycle, args=(float(cpu_rate), lambda: run_pids(mark), stop), daemon=True).start()
    return stop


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


def pem_der(pem: str) -> bytes:
    body = "".join(ln for ln in pem.strip().splitlines() if ln and not ln.startswith("-----"))
    return base64.b64decode(body)


class C:
    """The C functions the runner calls: WebKit's C SPI (languages, geolocation), Network.framework's proxy
    configuration, Security's certificate bytes."""

    def __init__(self, frameworks: Path) -> None:
        p, s, z = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        self.wk = wk = ctypes.CDLL(str(frameworks / BINARIES[1]))
        for name, res, args in (
            ("WKStringCreateWithUTF8CString", p, [s]), ("WKArrayCreateAdoptingValues", p, [ctypes.POINTER(p), z]),
            ("WKContextConfigurationSetOverrideLanguages", None, [p, p]), ("WKPageGetContext", p, [p]),
            ("WKContextGetGeolocationManager", p, [p]), ("WKGeolocationManagerSetProvider", None, [p, p]),
            ("WKGeolocationPositionCreate", p, [ctypes.c_double] * 4),
            ("WKGeolocationManagerProviderDidChangePosition", None, [p, p]),
        ):  # fmt: skip
            getattr(wk, name).restype, getattr(wk, name).argtypes = res, args
        self.nw = nw = ctypes.CDLL("/System/Library/Frameworks/Network.framework/Network")
        for name, res, args in (("nw_endpoint_create_host", p, [s, s]), ("nw_proxy_config_create_socksv5", p, [p]),
                                ("nw_proxy_config_create_http_connect", p, [p, p]),
                                ("nw_proxy_config_add_excluded_domain", None, [p, s])):  # fmt: skip
            getattr(nw, name).restype, getattr(nw, name).argtypes = res, args
        self.sec = sec = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        cf = self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        sec.SecTrustCopyCertificateChain.restype, sec.SecTrustCopyCertificateChain.argtypes = p, [p]
        sec.SecCertificateCopyData.restype, sec.SecCertificateCopyData.argtypes = p, [p]
        cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = ctypes.c_long, [p]
        cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = p, [p, ctypes.c_long]
        cf.CFDataGetLength.restype, cf.CFDataGetLength.argtypes = ctypes.c_long, [p]
        cf.CFDataGetBytePtr.restype, cf.CFDataGetBytePtr.argtypes = p, [p]
        cf.CFRelease.argtypes = [p]

    def override_languages(self, languages: list[str]) -> None:
        values = (ctypes.c_void_p * len(languages))(*[self.wk.WKStringCreateWithUTF8CString(x.encode())
                                                      for x in languages])  # fmt: skip
        self.wk.WKContextConfigurationSetOverrideLanguages(
            None, self.wk.WKArrayCreateAdoptingValues(values, len(languages))
        )

    def leaf_der(self, trust_ptr: int) -> bytes:
        chain = self.sec.SecTrustCopyCertificateChain(trust_ptr)
        if not chain:
            return b""
        try:
            if self.cf.CFArrayGetCount(chain) < 1:
                return b""
            data = self.sec.SecCertificateCopyData(self.cf.CFArrayGetValueAtIndex(chain, 0))
            try:
                return ctypes.string_at(self.cf.CFDataGetBytePtr(data), self.cf.CFDataGetLength(data))
            finally:
                self.cf.CFRelease(data)
        finally:
            self.cf.CFRelease(chain)


def pointer(obj) -> int:
    """The address of a PyObjC object or opaque pointer."""
    import objc

    for attr in ("__pointer__", "pointerAsInteger"):
        if hasattr(obj, attr):
            return int(getattr(obj, attr))
    return objc.pyobjc_id(obj)


class Session:
    """One WKWebView with the request applied, on this thread's run loop."""

    def __init__(self, req: dict, frameworks: Path) -> None:
        from AppKit import (
            NSApplication,
            NSApplicationActivationPolicyAccessory,
            NSApplicationActivationPolicyProhibited,
            NSBackingStoreBuffered,
        )
        from Foundation import NSMakeRect
        from WebKit import WKPreferences, WKUserContentController, WKWebsiteDataStore, WKWebView, WKWebViewConfiguration

        self.req, self.c, self.state = req, C(frameworks), {"loaded": 0, "error": None, "crashed": None}
        self.pending: list = []  # unanswered prompts and the delegates stay referenced while the view lives
        env = req.get("env") or {}
        languages = [str(x) for x in env.get("languages") or [] if x]
        if languages:  # before the first web process: it takes the languages at its creation
            self.c.override_languages(languages)
        app = NSApplication.sharedApplication()
        # a window on the desktop ("visible": a session's physical window) needs an app that may have one, no Dock icon
        visible = req.get("visible")
        policy = NSApplicationActivationPolicyAccessory if visible else NSApplicationActivationPolicyProhibited
        app.setActivationPolicy_(policy)
        cfg = WKWebViewConfiguration.alloc().init()
        store = WKWebsiteDataStore.nonPersistentDataStore()  # the run's own website data, as on Linux
        if req.get("proxy"):
            store.setProxyConfigurations_([self.proxy_config(str(req["proxy"]), req.get("bypass") or [])])
        cfg.setWebsiteDataStore_(store)
        prefs = cfg.preferences()
        switches = dict(req.get("switches") or {})
        if req.get("mock_capture"):  # the stock mock capture devices (0039, 0056 name and play them), and with them
            prefs._setMockCaptureDevicesEnabled_(True)  # navigator.mediaDevices, which Cocoa leaves off: never without
            switches.setdefault("MediaDevices", True)  # them (this Mac's own cameras and microphones)
        # GTK's identifier is the preference key less a trailing "Enabled": both forms; an unknown key is a no-op
        features = {str(f.key()): f for f in WKPreferences._features()}
        for key, on in switches.items():
            for k in (key, key + "Enabled", key.removesuffix("Enabled")):
                if k in features:
                    prefs._setEnabled_forFeature_(bool(on), features[k])
                    break
        if AUDIO_GESTURE in switches:  # WKWebView sets this preference from the configuration's media types at its init
            audio = 1 if switches[AUDIO_GESTURE] else 0  # WKAudiovisualMediaTypeAudio, or None
            cfg.setMediaTypesRequiringUserActionForPlayback_(audio)
        fonts = req.get("settings") or {}
        setters = {"default-font-family": prefs._setStandardFontFamily_,
                   "monospace-font-family": prefs._setFixedPitchFontFamily_,
                   "default-font-size": prefs._setDefaultFontSize_}  # fmt: skip
        for name, value in fonts.items():
            if name in setters:
                setters[name](value)
        content = WKUserContentController.alloc().init()
        _S[:] = [self]
        handler = _classes()["messages"].alloc().init()
        for name in req.get("message_handlers") or []:  # window.webkit.messageHandlers, posts ignored
            content.addScriptMessageHandler_name_(handler, str(name))
        if req.get("proxy"):  # Network.framework reaches these hosts directly, never through the proxy: refused
            content.addContentRuleList_(self.compile_rules(local_rules(req.get("bypass") or [])))
        cfg.setUserContentController_(content)
        inner, outer = window_sizes(req)
        self.inner, self.outer = inner, outer
        rect = NSMakeRect(0, 0, inner["width"], inner["height"])
        self.view = view = WKWebView.alloc().initWithFrame_configuration_(rect, cfg)
        if env.get("user_agent"):
            view.setCustomUserAgent_(str(env["user_agent"]))
        dsf = env.get("device_scale_factor")
        if dsf:
            view._setOverrideDeviceScaleFactor_(float(dsf))
        self.window = (
            _classes()["window"]
            .alloc()
            .initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(0, 0, outer["width"], outer["height"]), 0, NSBackingStoreBuffered, False
            )
        )
        self.window.contentView().addSubview_(view)  # at the bottom left: the browser's bars are above the view
        # the device's frontmost, focused page, as the GTK runner's window: a page WebKit thinks hidden (no window
        # server over SSH, or an occluded window) defers geolocation and throttles its timers and frames
        view._setWindowOcclusionDetectionEnabled_(False)
        self.window.orderFrontRegardless()
        self.window.makeFirstResponder_(view)
        self.nav = _classes()["navigation"].alloc().init()
        self.ui = _classes()["ui"].alloc().init()
        view.setNavigationDelegate_(self.nav)
        view.setUIDelegate_(self.ui)
        self.pending.append(handler)
        self.geolocation(env.get("geolocation") or {})

    def proxy_config(self, url: str, bypass: list):
        import objc

        scheme, _, rest = url.partition("://")
        host, _, port = rest.rstrip("/").rpartition(":")
        endpoint = self.c.nw.nw_endpoint_create_host(host.strip("[]").encode(), port.encode())
        if scheme.startswith("socks5"):
            config = self.c.nw.nw_proxy_config_create_socksv5(endpoint)
        elif scheme == "http":
            config = self.c.nw.nw_proxy_config_create_http_connect(endpoint, None)
        else:
            raise RuntimeError(f"no proxy of scheme {scheme} on the Cocoa port")
        for entry in bypass:  # LDS's own loopback pages: the proxy configuration excludes domains, not ports
            self.c.nw.nw_proxy_config_add_excluded_domain(config, str(entry).rpartition(":")[0].strip("[]").encode())
        return objc.objc_object(c_void_p=config)

    def compile_rules(self, rules: list):
        """A WKContentRuleList of `rules` (WebKit's content blocker JSON), compiled in a store of its own."""
        import atexit
        import shutil
        import tempfile

        from Foundation import NSURL
        from WebKit import WKContentRuleListStore

        where = tempfile.mkdtemp(prefix="lds-rules-")
        atexit.register(shutil.rmtree, where, ignore_errors=True)  # the compiled list stays mapped while the view lives
        got: dict = {}
        store = WKContentRuleListStore.storeWithURL_(NSURL.fileURLWithPath_(where))
        store.compileContentRuleListForIdentifier_encodedContentRuleList_completionHandler_(
            "lds-local", json.dumps(rules), lambda rule_list, error: got.update(list=rule_list, error=error)
        )
        self.spin(30, lambda: bool(got))
        if not got.get("list"):
            raise RuntimeError(f"the content rule list did not compile: {got.get('error')}")
        return got["list"]

    def geolocation(self, position: dict) -> None:
        """The session's position for a granted request (WebKit's C provider), never this Mac's Core Location: without
        a position a granted request finds none."""
        if position.get("latitude") is None or position.get("longitude") is None:
            fix = None
        else:
            fix = (float(position["latitude"]), float(position["longitude"]), float(position.get("accuracy") or 50))
        wk = self.c.wk
        manager = wk.WKContextGetGeolocationManager(wk.WKPageGetContext(pointer(
            self.view._pageRefForTransitionToWKWebView())))  # fmt: skip
        callback = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

        def start(mgr, _info) -> None:
            if fix is not None:
                wk.WKGeolocationManagerProviderDidChangePosition(mgr, wk.WKGeolocationPositionCreate(time.time(), *fix))

        class Provider(ctypes.Structure):  # WKGeolocationProviderV0
            _fields_ = [("version", ctypes.c_int), ("clientInfo", ctypes.c_void_p), ("start", callback),
                        ("stop", callback), ("accuracy", ctypes.c_void_p)]  # fmt: skip

        provider = Provider(0, None, callback(start), callback(lambda m, i: None), None)
        wk.WKGeolocationManagerSetProvider(manager, ctypes.addressof(provider))
        self.pending.append(provider)

    def permission(self, name: str) -> int:
        return PERMISSION.get(str((self.req.get("permissions") or {}).get(name, "prompt")), 0)

    def spin(self, seconds: float, until=lambda: False) -> None:
        from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop

        end = time.monotonic() + seconds
        while not until() and not self.state["crashed"] and time.monotonic() < end:
            NSRunLoop.currentRunLoop().runMode_beforeDate_(
                NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(0.005)
            )

    def load(self, url: str, timeout: float) -> None:
        from Foundation import NSURL, NSURLRequest

        seen = self.state["loaded"]
        self.state["error"] = None
        self.view.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))
        self.spin(timeout, lambda: self.state["loaded"] > seen or self.state["error"])
        if self.state["crashed"]:
            raise RuntimeError(f"web process crashed: {self.state['crashed']}")
        if self.state["error"]:  # as runner.py: no script on what shows after a failed load (a refused certificate)
            raise RuntimeError(self.state["error"])
        if self.state["loaded"] == seen:
            raise RuntimeError("timed out")

    def run_js(self, script: str, is_async: bool, timeout: float) -> tuple[bool, str]:
        """runner.py's evaluate (an expression's value as a string) or call_async (an async function body, awaited)."""
        from WebKit import WKContentWorld

        if is_async:
            body = (f"const v = await (async function () {{\n{script}\n}}).call(this);"
                    " return v === undefined ? 'undefined' : String(v);")  # fmt: skip
            args = {}
        else:  # the global scope's indirect eval, as WebKitGTK's evaluate_javascript
            body = "const v = (0, eval)(src); return v === undefined ? 'undefined' : String(v);"
            args = {"src": script}
        got: dict = {}

        def done(result, error) -> None:
            if error is not None:
                info = error.userInfo() or {}
                got["error"] = str(info.get("WKJavaScriptExceptionMessage") or error.localizedDescription())
            else:
                got["result"] = "undefined" if result is None else str(result)

        self.view.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_(
            body, args, None, WKContentWorld.pageWorld(), done
        )
        self.spin(timeout, lambda: bool(got))
        if self.state["crashed"]:
            raise RuntimeError(f"web process crashed: {self.state['crashed']}")
        if not got:
            raise RuntimeError("timed out")
        return ("result" in got), got.get("result", got.get("error"))

    def screenshot(self, timeout: float, full_page: bool = False) -> str:
        """The visible view as a PNG at CSS pixels; with `full_page` the whole document from its top (the web process
        paints the rect below the view too)."""
        from AppKit import NSBitmapImageRep, NSDeviceRGBColorSpace, NSGraphicsContext
        from Foundation import NSMakeRect
        from WebKit import WKSnapshotConfiguration

        cfg = WKSnapshotConfiguration.alloc().init()
        w, h = self.inner["width"], self.inner["height"]
        if full_page:
            ok, size = self.run_js("JSON.stringify([scrollX, scrollY, document.documentElement.scrollHeight])", False,
                                   timeout)  # fmt: skip
            x, y, doc = json.loads(size) if ok else (0, 0, h)
            h = max(int(doc), 1)
            cfg.setRect_(NSMakeRect(-float(x), -float(y), w, h))  # view coordinates: the document's top is above it
        cfg.setSnapshotWidth_(w)
        got: dict = {}
        self.view.takeSnapshotWithConfiguration_completionHandler_(cfg, lambda img, err: got.update(img=img, err=err))
        self.spin(timeout, lambda: bool(got))
        if not got.get("img"):
            raise RuntimeError(f"no snapshot: {got.get('err')}")
        rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
            None, w, h, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0
        )
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
        got["img"].drawInRect_(NSMakeRect(0, 0, w, h))
        NSGraphicsContext.restoreGraphicsState()
        return base64.b64encode(bytes(rep.representationUsingType_properties_(4, {}))).decode()  # 4: PNG


_S: list = []  # the run's Session: the delegates' methods answer for it (one per process)
_CLASSES: dict = {}


def _load_failed(error) -> None:
    """Not for a load the page replaced by its own navigation (NSURLErrorCancelled): that one finishes or fails."""
    if (str(error.domain()), int(error.code())) != ("NSURLErrorDomain", -999):
        _S[0].state["error"] = f"load failed: {error.localizedDescription()}"


def _classes() -> dict:
    """The Objective-C delegate classes (defined once per process), with the protocols PyObjC takes the blocks'
    signatures from; WebKit's private delegate calls get their signatures here."""
    if _CLASSES:
        return _CLASSES
    import objc
    from AppKit import NSWindow
    from Foundation import NSObject, NSURLCredential

    rect = b"{CGRect={CGPoint=dd}{CGSize=dd}}"
    decision = {"callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": b"q"}}}}
    frame_block = {"callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": rect}}}}
    private = (
        (b"_webView:getWindowFrameWithCompletionHandler:", 3, frame_block),
        (b"_webView:queryPermission:forOrigin:completionHandler:", 5, decision),
        (b"_webView:requestGeolocationPermissionForOrigin:initiatedByFrame:decisionHandler:", 5, decision),
    )
    # ... and the public ones' blocks (PyObjC's WebKit metadata has no signature for them)
    trust_block = {"callable": {"retval": {"type": b"v"},
                                "arguments": {0: {"type": b"^v"}, 1: {"type": b"q"}, 2: {"type": b"@"}}}}  # fmt: skip
    public = (
        (b"webView:didReceiveAuthenticationChallenge:completionHandler:", 4, trust_block),
        (b"webView:requestMediaCapturePermissionForOrigin:initiatedByFrame:type:decisionHandler:", 6, decision),
        (
            b"webView:requestDeviceOrientationAndMotionPermissionForOrigin:initiatedByFrame:decisionHandler:",
            5,
            decision,
        ),
    )
    for sel, idx, block in (*private, *public):  # by the classes' own names too: their methods are made from these
        for owner in (b"NSObject", b"LDSNavigationDelegate", b"LDSUIDelegate"):
            objc.registerMetaDataForSelector(owner, sel, {"arguments": {idx: block}})

    # no formal protocols: a protocol's template signatures would hide the blocks' (WebKit asks respondsToSelector:)
    class LDSNavigationDelegate(NSObject):
        def webView_didFinishNavigation_(self, view, nav) -> None:
            _S[0].state["loaded"] += 1

        def webView_didFailNavigation_withError_(self, view, nav, error) -> None:
            _load_failed(error)

        def webView_didFailProvisionalNavigation_withError_(self, view, nav, error) -> None:
            _load_failed(error)

        def webViewWebContentProcessDidTerminate_(self, view) -> None:
            _S[0].state["crashed"] = _S[0].state["crashed"] or "crashed"

        def terminated(self, view, reason) -> None:  # WebKit calls this instead of the public one: with the reason
            _S[0].state["crashed"] = TERMINATION.get(int(reason), "crashed")

        terminated = objc.selector(
            terminated, selector=b"_webView:webContentProcessDidTerminateWithReason:", signature=b"v@:@q"
        )

        def challenge(self, view, ch, handler) -> None:
            s, space = _S[0], ch.protectionSpace()
            if str(space.authenticationMethod()) != "NSURLAuthenticationMethodServerTrust":
                handler(1, None)  # NSURLSessionAuthChallengePerformDefaultHandling
                return
            trust, allowed = space.serverTrust(), (s.req.get("trust") or {}).get(str(space.host()))
            if (s.req.get("trust_proxy") and s.req.get("proxy")) or (
                    allowed and s.c.leaf_der(pointer(trust)) == pem_der(allowed)):  # fmt: skip
                handler(0, NSURLCredential.credentialForTrust_(trust))  # UseCredential: exactly this certificate
            else:
                handler(1, None)  # WebKit's own verification: any other certificate it would not take fails

        # a method taking a block is given by its selector: the protocol's alone has no block signature for PyObjC
        challenge = objc.selector(challenge, selector=public[0][0], signature=b"v@:@@@?")

    def keep_or_answer(answer_: int, handler) -> None:
        if answer_:
            handler(answer_)
        else:  # a prompt nobody answers: the request stays pending, as on a device whose user has not decided
            _S[0].pending.append(handler)

    def window_frame(self, view, handler) -> None:
        from AppKit import NSScreen

        # outerWidth/outerHeight: the device's window, at the screen's top left (screenX/screenY 0): AppKit's y grows
        # upward from the first screen's bottom, and WebKit flips it with that screen's height (none over SSH: 0)
        o, screens = _S[0].outer, NSScreen.screens()
        top = screens[0].frame().origin.y + screens[0].frame().size.height if screens else 0
        handler(((0, top - o["height"]), (o["width"], o["height"])))

    def query(self, view, name, origin, handler) -> None:
        handler(_S[0].permission(str(name)))

    def geolocation(self, view, origin, frame, handler) -> None:
        keep_or_answer(_S[0].permission("geolocation"), handler)

    # a private selector needs its name given (PyObjC exposes no method named with a leading underscore by itself),
    # and a block-taking one too (above)
    spi = {
        f"spi{i}": objc.selector(fn, selector=sel, signature=sig)
        for i, (fn, (sel, _, _), sig) in enumerate(
            zip((window_frame, query, geolocation), private, (b"v@:@@?", b"v@:@@@@?", b"v@:@@@@?"), strict=True)
        )
    }

    def media(self, view, origin, frame, kind, handler) -> None:  # WKMediaCaptureType: camera, microphone, both
        names = {0: ["camera"], 1: ["microphone"]}.get(int(kind), ["camera", "microphone"])
        answers = {_S[0].permission(n) for n in names}
        keep_or_answer(1 if answers == {1} else 2 if 2 in answers else 0, handler)

    spi["media"] = objc.selector(media, selector=public[1][0], signature=b"v@:@@@q@?")

    def orientation(self, view, origin, frame, handler) -> None:
        # DeviceOrientationEvent.requestPermission(): declined, as WebKitGTK answers it (it has no such request type);
        # WebKit's own answer is an alert sheet, which crashed this process without a window server
        handler(PERMISSION["denied"])

    spi["orientation"] = objc.selector(orientation, selector=public[2][0], signature=b"v@:@@@@?")
    LDSUIDelegate = objc.objc_class("LDSUIDelegate", (NSObject,), spi)

    class LDSMessageHandler(NSObject, protocols=[objc.protocolNamed("WKScriptMessageHandler")]):
        def userContentController_didReceiveScriptMessage_(self, controller, message) -> None:
            pass  # posts ignored, as on GTK

    class LDSKeyWindow(NSWindow):  # the key window without a window server session, as WebKitTestRunner's
        def canBecomeKeyWindow(self) -> bool:
            return True

        def isKeyWindow(self) -> bool:
            return True

    _CLASSES.update(navigation=LDSNavigationDelegate, ui=LDSUIDelegate, messages=LDSMessageHandler,
                    window=LDSKeyWindow)  # fmt: skip
    return _CLASSES


def main() -> None:
    try:
        req = json.loads(sys.stdin.readline() or "{}")
    except ValueError as e:
        return answer({"ok": False, "error": f"bad request json: {e}"})
    frameworks = Path(req.get("frameworks") or os.environ.get("LDS_WEBKIT_FRAMEWORKS") or ".")
    if os.environ.get("DYLD_FRAMEWORK_PATH") != str(frameworks):
        return answer({"ok": False, "error": f"webkit unavailable: DYLD_FRAMEWORK_PATH is not {frameworks} (a "
                                              "SIP-protected launcher strips it)"})  # fmt: skip
    try:
        lib, missing = patch_check(frameworks, req.get("markers") or ())
    except ImportError as e:
        return answer({"ok": False, "error": f"webkit unavailable: no PyObjC WebKit bindings ({e})"})
    if missing:
        return answer({"ok": False, "lib": lib, "missing": missing})
    if refused := [k for k in UNSUPPORTED if req.get(k)]:
        return answer({"ok": False, "error": f"not yet on the Cocoa port: {', '.join(refused)}"})
    # libxpc reads the __XPC_ variables when this process starts: the caller sets them (lds.runtime.webkit), a run
    # whose web process would miss a parameter is refused
    if lacking := sorted(k for k, v in xpc_environment(os.environ).items() if os.environ.get(k) != v):
        missing = ", ".join(lacking)
        return answer({"ok": False, "error": f"webkit unavailable: WebKit's processes would not get {missing}"})
    timeout = int(req.get("timeout_ms", 20000)) / 1000
    out: dict | None = {"ok": True}
    throttle = None
    try:
        s = Session(req, frameworks)
        throttle = cap_cpu(req.get("cpu_rate"))  # the pages' WebKit processes, from their first load on
        s.load(str(req.get("url") or "about:blank"), timeout)
        if int(req.get("settle_ms", 0)) > 0:
            s.spin(int(req["settle_ms"]) / 1000)
        action = req.get("action", "evaluate")
        if action == "serve":
            serve(s, timeout)
            out = None
        elif action == "screenshot":
            out["png_base64"] = s.screenshot(timeout)
        else:
            ok, value = s.run_js(str(req.get("script") or "navigator.userAgent"), action == "call_async", timeout)
            out = {"ok": True, "result": value} if ok else {"ok": False, "error": value}
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as e:
        out = {"ok": False, "error": str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"}
    finally:
        if throttle is not None:  # no process of the run left stopped when this one exits
            throttle.set()
            time.sleep(2 * DUTY_PERIOD)
            resume(run_pids(os.environ.get("LDS_RUN_MARK") or ""))
    if out is not None:
        answer(out)


# the live view's KeyboardEvent.key names -> AppKit's characters (NSEvent function keys) and key codes
KEYS = {"Enter": ("\r", 36), "Backspace": ("\x7f", 51), "Tab": ("\t", 48), "Escape": ("\x1b", 53),
        "Delete": ("", 117), "ArrowLeft": ("", 123), "ArrowRight": ("", 124),
        "ArrowDown": ("", 125), "ArrowUp": ("", 126), "Home": ("", 115), "End": ("", 119),
        "PageUp": ("", 116), "PageDown": ("", 121)}  # fmt: skip
MODIFIERS = ((1, 1 << 19), (2, 1 << 18), (4, 1 << 20), (8, 1 << 17))  # the live view's bits -> NSEventModifierFlag*
TOUCH = {"touchStart": 0, "touchMove": 1, "touchEnd": 2, "touchCancel": 3}  # -[WKWebView _ldsTouchEvent:...]'s phases


def deliver(s: Session, msg: dict) -> None:
    """One live-view input message as AppKit events of the view (mouse buttons, keys, text), a touch as the device's
    touch screen gives it (mac 0022's -[WKWebView _ldsTouchEvent:x:y:identifier:], at the view's points from its top
    left: the page's trusted touch and pointer events, a tap's mouse events and click, a pan that scrolls, mac 0024)."""
    from AppKit import NSEvent
    from Foundation import NSMakePoint

    kind, event = msg.get("type"), msg.get("event")
    if kind == "touch" and event in TOUCH:
        if s.view.respondsToSelector_("_ldsTouchEvent:x:y:identifier:"):  # a prefix without mac 0022: no touch screen
            s.view._ldsTouchEvent_x_y_identifier_(TOUCH[event], float(msg.get("x") or 0), float(msg.get("y") or 0),
                                                  int(msg.get("id") or 0))  # fmt: skip
        return
    flags = sum(f for bit, f in MODIFIERS if int(msg.get("modifiers") or 0) & bit)
    number = s.window.windowNumber()
    if kind == "mouse" and event in ("mouseMoved", "mousePressed", "mouseReleased"):
        x, y = float(msg.get("x") or 0), s.inner["height"] - float(msg.get("y") or 0)  # AppKit's y grows upward
        right = msg.get("button") == "right"
        types = {"mouseMoved": 5, "mousePressed": 3 if right else 1, "mouseReleased": 4 if right else 2}
        ev = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(  # noqa: E501
            types[event], NSMakePoint(x, y), flags, time.monotonic(), number, None, 0, 1, 1.0
        )
        {1: s.view.mouseDown_, 2: s.view.mouseUp_, 3: s.view.rightMouseDown_, 4: s.view.rightMouseUp_,
         5: s.view.mouseMoved_}[types[event]](ev)  # fmt: skip
        return
    if kind == "key" and event in ("keyDown", "keyUp"):
        key = str(msg.get("key") or "")
        chars, code = KEYS.get(key, (key, 0)) if key in KEYS or len(key) == 1 else (None, 0)
        presses = [(event, chars, code)] if chars else []
    elif kind == "text":
        presses = [(t, ch, 0) for ch in str(msg.get("text") or "")[:4096] for t in ("keyDown", "keyUp")]
    else:
        return
    for t, chars, code in presses:
        ev = NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(  # noqa: E501
            10 if t == "keyDown" else 11, NSMakePoint(0, 0), flags, time.monotonic(), number, None, chars, chars, False,
            code)  # fmt: skip
        (s.view.keyDown_ if t == "keyDown" else s.view.keyUp_)(ev)


def serve(s: Session, timeout: float) -> None:
    """runner.py's "serve": stdin messages drive the view until "close" or end of input; frames (the visible view)
    every 200 ms while someone watches and the view changed, a "url" message after each load."""
    inbox: queue.Queue = queue.Queue()

    def read() -> None:
        for line in sys.stdin:
            inbox.put(line)
        inbox.put(None)

    threading.Thread(target=read, daemon=True).start()
    cast = {"on": False, "last": "", "at": 0.0}
    url = [str(s.view.URL().absoluteString()) if s.view.URL() else ""]
    meta = {"deviceWidth": s.inner["width"], "deviceHeight": s.inner["height"]}
    answer({"type": "started", "url": url[0]})
    error = ""
    while not s.state["crashed"]:
        s.spin(0.05, until=lambda: not inbox.empty())  # input at once, at the pace it was sent (a finger's)
        now = str(s.view.URL().absoluteString()) if s.view.URL() else ""
        if now != url[0]:
            url[0] = now
            answer({"type": "url", "url": now})
        if cast["on"] and time.monotonic() - cast["at"] >= 0.2:
            cast["at"] = time.monotonic()
            try:
                png = s.screenshot(timeout)
            except RuntimeError:  # a frame missed while the page navigates
                png = cast["last"]
            if png != cast["last"]:
                cast["last"] = png
                answer({"type": "frame", "format": "png", "data": png, "metadata": meta})
        try:
            line = inbox.get_nowait()
        except queue.Empty:
            continue
        if line is None:
            break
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
                s.load(str(msg["url"]), timeout)
            elif kind == "reload":
                s.view.reload()
            elif kind == "evaluate":
                ok, value = s.run_js(str(msg.get("script") or ""), bool(msg.get("async")), timeout)
                answer({"type": "result", "id": msg.get("id"), "ok": ok,
                        **({"result": value} if ok else {"error": value})})  # fmt: skip
            elif kind == "screenshot":
                png = s.screenshot(timeout, full_page=bool(msg.get("full_page")))
                answer({"type": "screenshot", "id": msg.get("id"), "png_base64": png})
            else:
                deliver(s, msg)
        except (OSError, RuntimeError, KeyError, TypeError, ValueError) as e:
            if kind == "evaluate":
                answer({"type": "result", "id": msg.get("id"), "ok": False, "error": str(e)})
            elif kind == "screenshot":
                answer({"type": "screenshot", "id": msg.get("id"), "error": str(e)})
            elif kind in ("navigate", "reload"):
                error = str(e)
    if s.state["crashed"]:
        error = f"web process crashed: {s.state['crashed']}"
    answer({"type": "exit", "error": error})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        where = Path(os.environ.get("LDS_WEBKIT_FRAMEWORKS") or ".")
        try:
            found_lib, absent = patch_check(where, sys.argv[2:])
        except ImportError as e:  # no PyObjC: no runner here
            sys.stderr.write(f"no PyObjC WebKit bindings: {e}\n")
            raise SystemExit(1) from e
        answer({"lib": found_lib, "missing": absent})
    else:
        main()
