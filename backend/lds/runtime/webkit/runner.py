# mypy: ignore-errors
"""WebKitGTK runner: one browsing operation, or one interactive session, on a real WebKit engine (Safari/iOS profiles).

Runs under the SYSTEM python3 (needs PyGObject + WebKit2 GI, which the LDS venv does not carry) and a virtual
display (xvfb). Reads one JSON request on stdin, applies the profile environment to a WebKitGTK WebView, performs the
action and writes one JSON line on stdout. Standard library + gi only, so it stays importable without LDS.

Request: {"env": {...BrowserEnvironmentConfig fields...}, "url": "...",
          "action": "evaluate"|"call_async"|"screenshot"|"serve",
          "script": "<js: an expression for evaluate, an async function body for call_async>", "timeout_ms": 20000,
          "cgroup": "<a cgroup v2 directory with a cpu.max quota, joined first; optional>",
          "proxy": "<http://127.0.0.1:port: every request goes there; optional>",
          "bypass": ["<host:port reached without the proxy>", ...],
          "trust": {"<host>": "<PEM of the one certificate allowed for that host>"},
          "settings": {"<WebKitSettings property>": <value>, ...: Safari's generic font families and sizes},
          "switches": {"<WebKit feature identifier>": true|false, ...: build features and stock preferences},
          "window": {"outer": {"width": w, "height": h}, "inner": {"width": w, "height": h}},
          "permissions": {"<Permissions API name>": "granted"|"denied"|"prompt", ...},
          "mock_capture": true|false,
          "message_handlers": ["<script message handler name>", ...]}
call_async awaits the body's result (a promise resolves first), e.g. "return JSON.stringify(await probe())".
The page is in a real, focused toplevel window at the top left of the virtual screen: the web view has the device's
inner size (window.innerWidth/innerHeight), the window its outer size (outerWidth/outerHeight: the browser's own bars
above the page); without "window" both are the screen's size.
Applied natively by WebKit: user_agent and "settings" (WebKitSettings), timezone (TZ), locale (LC_ALL/LANG: only for a
locale installed on the host), env.languages (the stock preferred languages: navigator.language, Accept-Language and
Intl's default locale), "permissions" (the stock query-permission-state and permission-request answers: granted,
denied, or a prompt nobody answers), env.geolocation (the stock geolocation manager: the position a granted request
gets), "mock_capture" (WebKit's mock capture devices, named by patch 0039), "message_handlers" (the stock script
message handlers: window.webkit.messageHandlers, as a WKWebView app's), the Safari engine surface itself (no
navigator.userAgentData / deviceMemory / Battery / NetworkInformation, webkit-3d, Apple WebGL strings). The rest is
applied by the patched WebKitGTK from parameters the caller puts in the process environment (navigator.platform,
hardwareConcurrency, standalone, audioSession, WebGL GPU identity, touch, the screen, Safari's event interfaces, a
phone's viewport, the device's WebGL (in workers with the AllowWebGLInWorkers switch of "switches"), its media types,
key system, storage quota, Accept-Language, CSS and form controls, raster, FONTCONFIG_FILE, the audio server, and
Chrome for iOS's own page-world scripts for its profiles (0051); native/webkit). The runner injects no script.
Nothing else of env is applied.
A crashed web process ends the run with {"ok": false, "error": "web process crashed: <reason>"} at once.

"serve" keeps the session open for a person (the live view) and an agent: after the first load the runner writes
{"type": "started", "url": ...} and then reads one JSON message per line on stdin (the live view's: "mouse", "wheel",
"key", "touch", "navigate", "reload"; "text" types a string; "timezone" {"timezone": zone} (a new exit's
zone) takes effect at the next main-frame GET navigation, which runs in a new web process with TZ set to it (a web
process reads TZ when it starts; WebKitGTK has no zone change for a running one); "screencast" {"on": bool} starts or
stops PNG frames of the view at CSS pixels {"type": "frame", "format": "png", "data": <base64>, "metadata":
{"deviceWidth", "deviceHeight"}}, sent when the view changed; "evaluate" {"id", "script",
"async"} answers {"type": "result", "id", "ok", "result"|"error"}; "screenshot" {"id"} answers {"type": "screenshot",
"id", "png_base64"}; "close" ends it) and writes one JSON line per answer, frame or event ({"type": "url"} after each
load, {"type": "exit", "error"} at the end). Input becomes GTK events of the web view, as a device delivers them: a
touch is a touch sequence (TOUCH_BEGIN/UPDATE/END), so the page gets touch and pointer events and WebKit's own tap
gestures; mouse, wheel and keys are pointer, scroll and key events.

Before anything runs, the runner checks the libwebkit2gtk it loaded for the request's "markers" (the LDS patches'
parameter names) and answers {"ok": false, "lib": ..., "missing": [...]} without them: the library is read on every
run, so a stock one installed under a running LDS (an apt upgrade) is refused. `runner.py --probe MARKER...` prints
the same check alone ({"lib": ..., "missing": [...]}), without a display.
"""

from __future__ import annotations

import base64
import ctypes
import json
import mmap
import os
import sys
import threading
from pathlib import Path


def patch_check(webkit2, markers) -> tuple[str, list[str]]:
    """The libwebkit2gtk this process loaded and the `markers` missing from that file."""
    webkit2.get_major_version()  # the typelib loads the library on first use
    with open("/proc/self/maps") as maps:
        lib = next(ln.split()[-1] for ln in maps if "libwebkit2gtk-4.1.so" in ln)
    with open(lib, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        return lib, [k for k in markers if m.find(k.encode() + b"\0") < 0]


def probe(markers) -> None:
    import gi

    gi.require_version("WebKit2", "4.1")
    from gi.repository import WebKit2

    lib, missing = patch_check(WebKit2, markers)
    print(json.dumps({"lib": lib, "missing": missing}))


def _fail(msg: str) -> None:
    sys.stdout.write(json.dumps({"ok": False, "error": msg}) + "\n")
    sys.stdout.flush()
    raise SystemExit(0)


# GTK3's event structs (gdkevents.h, x86-64 ABI): the fields a synthesized event needs.
class _Head(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("window", ctypes.c_void_p), ("send_event", ctypes.c_int8),
                ("time", ctypes.c_uint32)]  # fmt: skip


class _Motion(ctypes.Structure):
    _fields_ = [*_Head._fields_, ("x", ctypes.c_double), ("y", ctypes.c_double), ("axes", ctypes.c_void_p),
                ("state", ctypes.c_uint), ("is_hint", ctypes.c_int16), ("device", ctypes.c_void_p),
                ("x_root", ctypes.c_double), ("y_root", ctypes.c_double)]  # fmt: skip


class _Button(ctypes.Structure):
    _fields_ = [*_Head._fields_, ("x", ctypes.c_double), ("y", ctypes.c_double), ("axes", ctypes.c_void_p),
                ("state", ctypes.c_uint), ("button", ctypes.c_uint), ("device", ctypes.c_void_p),
                ("x_root", ctypes.c_double), ("y_root", ctypes.c_double)]  # fmt: skip


class _Touch(ctypes.Structure):
    _fields_ = [*_Head._fields_, ("x", ctypes.c_double), ("y", ctypes.c_double), ("axes", ctypes.c_void_p),
                ("state", ctypes.c_uint), ("sequence", ctypes.c_void_p), ("emulating_pointer", ctypes.c_int),
                ("device", ctypes.c_void_p), ("x_root", ctypes.c_double), ("y_root", ctypes.c_double)]  # fmt: skip


class _Scroll(ctypes.Structure):
    _fields_ = [*_Head._fields_, ("x", ctypes.c_double), ("y", ctypes.c_double), ("state", ctypes.c_uint),
                ("direction", ctypes.c_int), ("device", ctypes.c_void_p), ("x_root", ctypes.c_double),
                ("y_root", ctypes.c_double), ("delta_x", ctypes.c_double), ("delta_y", ctypes.c_double),
                ("is_stop", ctypes.c_uint)]  # fmt: skip


class _Key(ctypes.Structure):
    _fields_ = [*_Head._fields_, ("state", ctypes.c_uint), ("keyval", ctypes.c_uint), ("length", ctypes.c_int),
                ("string", ctypes.c_void_p), ("hardware_keycode", ctypes.c_uint16), ("group", ctypes.c_uint8),
                ("is_modifier", ctypes.c_uint)]  # fmt: skip


MOTION, PRESS, RELEASE, KEY_PRESS, KEY_RELEASE, SCROLL = 3, 4, 7, 8, 9, 31  # GdkEventType
ZONE_SWAP: dict[str, str | None] = {"zone": None}  # the zone the next navigation's web process takes
TOUCH = {"touchStart": 37, "touchMove": 38, "touchEnd": 39, "touchCancel": 40}
SHIFT, CONTROL, MOD1, BUTTON1, META = 1 << 0, 1 << 2, 1 << 3, 1 << 8, 1 << 28  # GdkModifierType
BUTTONS = {"left": 1, "middle": 2, "right": 3}
# the live view's KeyboardEvent.key names -> GDK keyval names (one character: its own keyval)
KEYS = {"Enter": "Return", "Backspace": "BackSpace", "Tab": "Tab", "Escape": "Escape", "Delete": "Delete",
        "ArrowLeft": "Left", "ArrowRight": "Right", "ArrowUp": "Up", "ArrowDown": "Down", "Home": "Home",
        "End": "End", "PageUp": "Page_Up", "PageDown": "Page_Down", "Shift": "Shift_L", "Control": "Control_L",
        "Alt": "Alt_L", "Meta": "Meta_L", " ": "space", "Insert": "Insert"}  # fmt: skip


class Input:
    """Synthesized GTK events for the web view (its own GdkWindow): what a device's touch screen, mouse and keyboard
    deliver through the toolkit. ctypes: PyGObject cannot set a touch event's sequence."""

    def __init__(self, gdk_mod, glib_mod, view) -> None:
        self.Gdk, self.GLib, self.view = gdk_mod, glib_mod, view
        self.gdk = ctypes.CDLL("libgdk-3.so.0")
        self.gtk = ctypes.CDLL("libgtk-3.so.0")
        self.gobject = ctypes.CDLL("libgobject-2.0.so.0")
        self.glib = ctypes.CDLL("libglib-2.0.so.0")
        self.gdk.gdk_event_new.restype = ctypes.c_void_p
        self.gdk.gdk_event_new.argtypes = [ctypes.c_int]
        for fn in ("gdk_event_set_device", "gdk_event_set_source_device"):
            getattr(self.gdk, fn).argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.gdk.gdk_event_free.argtypes = [ctypes.c_void_p]
        self.gtk.gtk_main_do_event.argtypes = [ctypes.c_void_p]
        self.gobject.g_object_ref.argtypes = [ctypes.c_void_p]
        self.gobject.g_object_ref.restype = ctypes.c_void_p
        self.glib.g_strdup.argtypes = [ctypes.c_char_p]
        self.glib.g_strdup.restype = ctypes.c_void_p
        ctypes.pythonapi.PyCapsule_GetPointer.restype = ctypes.c_void_p
        ctypes.pythonapi.PyCapsule_GetPointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
        seat = gdk_mod.Display.get_default().get_default_seat()
        self.pointer, self.keyboard = seat.get_pointer(), seat.get_keyboard()
        self.buttons = 0  # held mouse buttons (state mask)

    @staticmethod
    def _ptr(obj) -> int:
        return ctypes.pythonapi.PyCapsule_GetPointer(obj.__gpointer__, None)

    def _send(self, kind: int, struct, fields: dict, device) -> None:
        win = self.view.get_window()
        ev = self.gdk.gdk_event_new(kind)
        e = struct.from_address(ev)
        e.window = self.gobject.g_object_ref(self._ptr(win))  # gdk_event_free unrefs it
        e.send_event = 1
        e.time = (self.GLib.get_monotonic_time() // 1000) & 0xFFFFFFFF
        if "x" in fields:
            ox, oy = win.get_origin()[1:]
            e.x_root, e.y_root = fields["x"] + ox, fields["y"] + oy
        for name, value in fields.items():
            setattr(e, name, value)
        if hasattr(e, "device"):
            e.device = self._ptr(device)
        self.gdk.gdk_event_set_device(ev, self._ptr(device))
        self.gdk.gdk_event_set_source_device(ev, self._ptr(device))
        self.gtk.gtk_main_do_event(ev)
        self.gdk.gdk_event_free(ev)

    @staticmethod
    def _mods(msg: dict) -> int:
        m = int(msg.get("modifiers") or 0)  # the live view's: 1 alt, 2 ctrl, 4 meta, 8 shift
        return (MOD1 if m & 1 else 0) | (CONTROL if m & 2 else 0) | (META if m & 4 else 0) | (SHIFT if m & 8 else 0)

    def handle(self, msg: dict) -> None:
        kind, event = msg.get("type"), msg.get("event")
        x, y = float(msg.get("x") or 0), float(msg.get("y") or 0)
        state = self._mods(msg)
        if kind == "mouse":
            button = BUTTONS.get(msg.get("button"), 1)
            if event == "mouseMoved":
                self._send(MOTION, _Motion, {"x": x, "y": y, "state": state | self.buttons}, self.pointer)
            elif event in ("mousePressed", "mouseReleased"):
                press = event == "mousePressed"
                self._send(PRESS if press else RELEASE, _Button,
                           {"x": x, "y": y, "state": state | self.buttons, "button": button}, self.pointer)  # fmt: skip
                mask = BUTTON1 << (button - 1)
                self.buttons = self.buttons | mask if press else self.buttons & ~mask
        elif kind == "wheel":  # smooth scrolling: GTK's deltas are in scroll steps
            dx, dy = float(msg.get("deltaX") or 0) / 40, float(msg.get("deltaY") or 0) / 40
            self._send(SCROLL, _Scroll, {"x": x, "y": y, "state": state, "direction": 4, "delta_x": dx,
                                         "delta_y": dy}, self.pointer)  # fmt: skip
        elif kind == "touch" and event in TOUCH:
            sequence = int(msg.get("id") or 0) + 1  # a non-NULL GdkEventSequence per finger
            self._send(TOUCH[event], _Touch, {"x": x, "y": y, "state": state, "sequence": sequence}, self.pointer)
        elif kind == "key" and event in ("keyDown", "keyUp"):
            self._key(str(msg.get("key") or ""), event == "keyDown", state)
        elif kind == "text":
            for ch in str(msg.get("text") or "")[:4096]:
                self._key(ch, True, 0)
                self._key(ch, False, 0)

    def _key(self, key: str, down: bool, state: int) -> None:
        Gdk = self.Gdk
        if len(key) == 1 and key != " ":
            keyval, text = Gdk.unicode_to_keyval(ord(key)), key
        elif key in KEYS:
            keyval, text = Gdk.keyval_from_name(KEYS[key]), " " if key == " " else ""
        else:
            return
        if key == "Enter":
            text = "\r"
        found, entries = Gdk.Keymap.get_default().get_entries_for_keyval(keyval)
        code = entries[0].keycode if found and entries else 0
        raw = text.encode()
        self._send(KEY_PRESS if down else KEY_RELEASE, _Key,
                   {"state": state, "keyval": keyval, "length": len(raw), "string": self.glib.g_strdup(raw),
                    "hardware_keycode": code, "is_modifier": int(key in ("Shift", "Control", "Alt", "Meta"))},
                   self.keyboard)  # fmt: skip


_LANG_DEFAULT_REGION = {
    "ar": "ar_SA",
    "bg": "bg_BG",
    "ca": "ca_ES",
    "cs": "cs_CZ",
    "da": "da_DK",
    "de": "de_DE",
    "el": "el_GR",
    "en": "en_US",
    "es": "es_ES",
    "fi": "fi_FI",
    "fr": "fr_FR",
    "he": "he_IL",
    "hi": "hi_IN",
    "hr": "hr_HR",
    "hu": "hu_HU",
    "id": "id_ID",
    "it": "it_IT",
    "ja": "ja_JP",
    "ko": "ko_KR",
    "nb": "nb_NO",
    "nl": "nl_NL",
    "no": "nb_NO",
    "pl": "pl_PL",
    "pt": "pt_PT",
    "ro": "ro_RO",
    "ru": "ru_RU",
    "sk": "sk_SK",
    "sl": "sl_SI",
    "sr": "sr_RS",
    "sv": "sv_SE",
    "th": "th_TH",
    "tr": "tr_TR",
    "uk": "uk_UA",
    "vi": "vi_VN",
    "zh": "zh_CN",
}


def _posix_locale_env(tag: str) -> tuple[str, str]:
    """Return (LC_ALL/LANG value, LANGUAGE value) for a BCP 47 locale tag so glibc setlocale(), ICU, and gettext
    all resolve it (bare language tags like 'ru' fail setlocale as 'ru.UTF-8' and fall back to 'C')."""
    import contextlib
    import locale as _locale

    raw = tag.strip().split(".", 1)[0].split("@", 1)[0]
    parts = [p for p in raw.replace("_", "-").split("-") if p]
    if not parts:
        return "C.UTF-8", ""
    lang = parts[0].lower()
    region = next((p.upper() for p in parts[1:] if len(p) == 2 and p.isalpha()), None)
    if lang == "zh" and not region:
        script = next((p.lower() for p in parts[1:] if len(p) == 4 and p.isalpha()), "")
        region = "TW" if script == "hant" else "CN"
    posix = f"{lang}_{region}" if region else _LANG_DEFAULT_REGION.get(lang, f"{lang}_{lang.upper()}")
    language = f"{posix}:{lang}" if posix != lang else lang
    # Verify glibc actually has this UTF-8 locale; if not, keep gettext/LANGUAGE working with en_US.UTF-8 / C.UTF-8.
    chosen = f"{posix}.UTF-8"
    with contextlib.suppress(_locale.Error):
        prev = _locale.setlocale(_locale.LC_CTYPE)
        try:
            _locale.setlocale(_locale.LC_CTYPE, chosen)
        except _locale.Error:
            for fb in ("en_US.UTF-8", "C.UTF-8"):
                try:
                    _locale.setlocale(_locale.LC_CTYPE, fb)
                    chosen = fb
                    break
                except _locale.Error:
                    continue
        finally:
            with contextlib.suppress(_locale.Error):
                _locale.setlocale(_locale.LC_CTYPE, prev)
    return chosen, language


def main() -> None:
    try:
        req = json.loads(sys.stdin.readline() or "{}")
    except ValueError as e:
        _fail(f"bad request json: {e}")
    if req.get("cgroup"):  # this run's CPU quota (cpu.max): joined before WebKit starts, so its processes inherit it
        try:
            Path(req["cgroup"], "cgroup.procs").write_text(str(os.getpid()), encoding="utf-8")
        except OSError as e:
            _fail(f"cannot join the CPU quota cgroup {req['cgroup']}: {e}")
    env = req.get("env") or {}
    # TZ and locale must be in the environment before ICU initializes inside the (web) process.
    if env.get("timezone"):
        os.environ["TZ"] = str(env["timezone"])
    if env.get("locale"):
        lc, language = _posix_locale_env(str(env["locale"]))
        os.environ["LC_ALL"] = os.environ["LANG"] = lc
        if language:
            os.environ["LANGUAGE"] = language

    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gdk, GLib, Gtk, WebKit2
    except (ValueError, ImportError) as e:  # no WebKitGTK on this host
        _fail(f"webkit unavailable: {e}")
    lib, missing = patch_check(WebKit2, req.get("markers") or ())
    if missing:  # not the LDS-patched library: nothing runs on it
        sys.stdout.write(json.dumps({"ok": False, "lib": lib, "missing": missing}) + "\n")
        return

    # every request through the given proxy (the LDS TLS proxy: the snapshot's Safari TLS/HTTP2 fingerprint). TLS errors
    # stay fatal; "trust" allows, per host, exactly the leaf certificate the proxy presents for it (GnuTLS ignores
    # SSL_CERT_FILE, so a CA cannot be trusted per process); any other certificate fails. The proxy verifies the real
    # upstream certificate itself and answers 502 when it is bad (lds.runtime.tls_proxy).
    ctx = WebKit2.WebContext.get_default()
    # the web process, which holds the page, in WebKitGTK's bubblewrap sandbox (the 4.1 API's default is none: no
    # seccomp, the host's namespaces), with only the session's own paths added to what WebKit's launcher binds
    # ("sandbox": lds.runtime.webkit.sandbox_paths); WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS still turns it off
    if req.get("sandbox") is not None:
        ctx.set_sandbox_enabled(True)
        for path, read_only in req["sandbox"]:
            ctx.add_path_to_sandbox(str(path), bool(read_only))
    if req.get("cookie_db"):
        import fcntl

        # Hold the directory lock until this runner exits. Stopped-profile
        # operations and a second runner must never race either cookie jar.
        directory = os.open(Path(req["cookie_db"]).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _fail("the WebKit cookie profile is in use")
        ctx.get_cookie_manager().set_persistent_storage(req["cookie_db"], WebKit2.CookiePersistentStorage.SQLITE)
    # "trust_proxy" (an interactive session on its TLS proxy, which a person browses anywhere): the proxy is WebKit's
    # only TLS peer (every request goes to it, the bypass is LDS's own http pages) and verifies each origin's real
    # certificate itself (502 otherwise), so the leaf certificates it presents need no per-host "trust"
    trusting = bool(req.get("trust_proxy") and req.get("proxy"))
    ctx.set_tls_errors_policy(WebKit2.TLSErrorsPolicy.IGNORE if trusting else WebKit2.TLSErrorsPolicy.FAIL)
    if req.get("proxy"):  # "bypass": host:port entries (LDS's own loopback pages) WebKit reaches without the proxy
        bypass = [str(b) for b in req.get("bypass") or []] or None
        settings = WebKit2.NetworkProxySettings.new(str(req["proxy"]), bypass)
        ctx.set_network_proxy_settings(WebKit2.NetworkProxyMode.CUSTOM, settings)
    if req.get("trust"):
        from gi.repository import Gio

        for host, pem in req["trust"].items():
            ctx.allow_tls_certificate_for_host(Gio.TlsCertificate.new_from_pem(pem, -1), host)

    # a real, undecorated toplevel at the top left (no window manager on the virtual display): the browser's bars are
    # the window's part above the view, so outerWidth/outerHeight and innerWidth/innerHeight are the device's
    size = env.get("screen") or env.get("viewport") or {}
    whole = {"width": int(size.get("width", 1024)), "height": int(size.get("height", 768))}
    window = req.get("window") or {}
    inner, outer = window.get("inner") or whole, window.get("outer") or window.get("inner") or whole
    iw, ih = int(inner["width"]), int(inner["height"])
    ow, oh = max(int(outer["width"]), iw), max(int(outer["height"]), ih)
    win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    win.set_decorated(False)
    win.set_resizable(False)
    win.move(0, 0)
    win.set_default_size(ow, oh)
    # navigator.language, the Accept-Language header and Intl's default locale (stock WebKitGTK API; navigator.languages
    # is the primary language only, as in Safari)
    languages = [str(x) for x in env.get("languages") or [] if x]
    if languages:
        ctx.set_preferred_languages(languages)
    position = env.get("geolocation") or {}
    if position.get("latitude") is not None and position.get("longitude") is not None:
        manager = ctx.get_geolocation_manager()
        fix = WebKit2.GeolocationPosition.new(float(position["latitude"]), float(position["longitude"]),
                                              float(position.get("accuracy") or 50))  # fmt: skip

        def start(mgr) -> bool:  # WebKit's own provider would ask GeoClue (none here): the session's position
            mgr.update_position(fix)
            return True

        manager.connect("start", start)
    # prefers-color-scheme and prefers-reduced-motion: the device's, never this desktop's
    desktop = Gtk.Settings.get_default()
    desktop.set_property("gtk-application-prefer-dark-theme", env.get("color_scheme") == "dark")
    desktop.set_property("gtk-enable-animations", env.get("reduced_motion") != "reduce")
    settings = WebKit2.Settings()
    if req.get("mock_capture"):  # patch 0039 names them as the device's cameras and microphones
        settings.set_property("enable-mock-capture-devices", True)
    if env.get("user_agent"):
        settings.set_user_agent(str(env["user_agent"]))
    for name, value in (req.get("settings") or {}).items():  # Safari's generic font families and sizes
        settings.set_property(name, value)
    # the LDS prefix's build features (WebRTC, Gamepad, ...) and the stock preferences a device needs: each WebKit
    # feature switch as asked, build features off by default; a library without one (the stock package) has nothing
    # to switch off, but one asked for must exist
    switches = req.get("switches") or {}
    if switches:
        listed = WebKit2.Settings.get_all_features()
        found = {f.get_identifier(): f for f in (listed.get(i) for i in range(listed.get_length()))}
        for ident, on in switches.items():
            if ident in found:
                settings.set_feature_enabled(found[ident], bool(on))
            elif on and ident != "ModelElement":  # Capture-specific. Some ports do not build a model player.
                _fail(f"this WebKitGTK has no feature switch {ident}")
    # set before the view exists: shared and service workers take the preferences its page was created with
    view = WebKit2.WebView(settings=settings)
    for name in req.get("message_handlers") or []:  # window.webkit.messageHandlers in the page's world; posts ignored
        content = view.get_user_content_manager()
        try:
            content.register_script_message_handler(str(name), None)
        except TypeError:  # WebKitGTK before 2.40: no world argument
            content.register_script_message_handler(str(name))
    view.set_size_request(iw, ih)
    page = Gtk.Fixed()  # the view at the bottom left of the window: the browser's bars are above it
    page.set_size_request(ow, oh)
    page.put(view, 0, oh - ih)
    win.add(page)
    win.show_all()
    view.grab_focus()

    def focus() -> bool:  # no window manager: GDK sets the X input focus itself
        if win.get_window() is not None:
            win.get_window().focus(Gdk.CURRENT_TIME)
        return False

    GLib.idle_add(focus)

    out: dict[str, object] = {"ok": True}
    action, script = req.get("action", "evaluate"), req.get("script") or "navigator.userAgent"
    crashed: dict[str, str] = {}
    lock = threading.Lock()

    def emit(msg: dict) -> None:
        with lock:
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    def on_terminated(wv, reason) -> None:
        if reason == WebKit2.WebProcessTerminationReason.TERMINATED_BY_API:
            return  # the runner's own: a navigation's new web process for a new zone (swap_zone)
        # a crashed web process would leave the run waiting for its timeout (or a JS error without the reason)
        crashed["reason"] = reason.value_nick
        out.update(ok=False, error=f"web process crashed: {reason.value_nick}")
        Gtk.main_quit()

    view.connect("web-process-terminated", on_terminated)

    def swap_zone(wv, decision, kind) -> bool:
        """the first main-frame GET navigation after a "timezone" message loads in a new web process, which
        inherits the runner's new TZ; a POST (its body) goes on in the old one and the next GET swaps."""
        request = decision.get_navigation_action().get_request() if ZONE_SWAP["zone"] and kind == (
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION) else None  # fmt: skip
        if request is None or (request.get_http_method() or "GET") != "GET":
            return False
        ZONE_SWAP["zone"] = None
        decision.ignore()

        def reload() -> bool:
            ctx, model = wv.get_context(), wv.get_context().get_cache_model()
            ctx.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)  # empties the web process cache (old zone)
            ctx.set_cache_model(model)
            wv.terminate_web_process()
            wv.load_request(request)
            return False

        GLib.idle_add(reload)
        return True

    view.connect("decide-policy", swap_zone)

    # the profile's permission states: navigator.permissions.query answers and the requests' outcome; "prompt" (and a
    # name the profile does not set) is a prompt nobody answers, as on a device whose user has not decided yet
    permissions = {str(k): str(v) for k, v in (req.get("permissions") or {}).items()}
    states = {"granted": WebKit2.PermissionState.GRANTED, "denied": WebKit2.PermissionState.DENIED}
    pending: list = []  # unanswered requests stay referenced: a dropped one would be denied

    def on_query(wv, query) -> bool:
        state = states.get(permissions.get(query.get_name(), ""))
        if state is None:
            return False  # WebKit's own answer: prompt
        query.finish(state)
        return True

    def requested(request) -> list[str]:
        if isinstance(request, WebKit2.GeolocationPermissionRequest):
            return ["geolocation"]
        if isinstance(request, WebKit2.NotificationPermissionRequest):
            return ["notifications"]
        if isinstance(request, WebKit2.UserMediaPermissionRequest):
            return [n for n, on in (("camera", request.props.is_for_video_device),
                                    ("microphone", request.props.is_for_audio_device)) if on]  # fmt: skip
        return []

    key_system = getattr(WebKit2, "MediaKeySystemPermissionRequest", None)

    def on_permission(wv, request) -> bool:
        if key_system is not None and isinstance(request, key_system):  # Safari asks nobody before EME access
            request.allow()
            return True
        names = requested(request)
        if not names:
            return False  # WebKit's own default for the rest
        answers = {permissions.get(n, "prompt") for n in names}
        if answers == {"granted"}:
            request.allow()
        elif "denied" in answers:
            request.deny()
        else:
            pending.append(request)
        return True

    view.connect("query-permission-state", on_query)
    view.connect("permission-request", on_permission)

    def quit_after_error() -> bool:
        Gtk.main_quit()  # unless the web process crashed meanwhile, the call's own error stands
        return False

    def finish(wv, res):
        try:
            if action == "screenshot":
                out["png_base64"] = png(wv.get_snapshot_finish(res))
            elif action == "call_async":
                out["result"] = wv.call_async_javascript_function_finish(res).to_string()
            else:
                out["result"] = wv.evaluate_javascript_finish(res).to_string()
        except Exception as e:  # noqa: BLE001 - report any engine error back to LDS
            if not crashed:
                out.update(ok=False, error=f"{type(e).__name__}: {e}")
                # a dying web process fails the call before web-process-terminated arrives: give it a moment
                GLib.timeout_add(500, quit_after_error)
                return
        Gtk.main_quit()

    def png(surface) -> str:
        gi.require_foreign("cairo", "Surface")  # pycairo converter for the snapshot's cairo.Surface
        import tempfile

        tmp = Path(tempfile.mkstemp(suffix=".png")[1])
        surface.write_to_png(str(tmp))
        data = base64.b64encode(tmp.read_bytes()).decode()
        tmp.unlink()
        return data

    def act() -> bool:
        if action == "screenshot":
            view.get_snapshot(WebKit2.SnapshotRegion.FULL_DOCUMENT, WebKit2.SnapshotOptions.NONE, None, finish)
        elif action == "call_async":
            view.call_async_javascript_function(str(script), -1, None, None, None, None, finish)
        else:
            view.evaluate_javascript(str(script), -1, None, None, None, finish)
        return False

    # settle_ms lets a dynamic page (a fingerprinting test) finish computing after load before we read/screenshot it
    settle_ms = int(req.get("settle_ms", 0))
    done = {"fired": False, "committed": False, "failed": None, "interrupted": None}
    serving = action == "serve"

    def on_failed(wv, event, uri, error) -> bool:  # FINISHED follows
        if done["fired"]:
            return False
        why = f"load failed: {uri}: {error.message}"
        if error.matches(WebKit2.network_error_quark(), WebKit2.NetworkError.CANCELLED) or error.matches(
            WebKit2.policy_error_quark(), WebKit2.PolicyError.FRAME_LOAD_INTERRUPTED_BY_POLICY_CHANGE
        ):
            done["interrupted"] = why  # by the page's own navigation or download
        else:
            done["failed"] = why  # the page the script would run on is not the one requested
        return False

    def interrupted(why) -> bool:
        """The page navigated on (the next FINISHED acts), or stays: a download, or no page at all."""
        if not done["fired"] and not view.is_loading():
            if not done["committed"]:
                done["failed"] = why
            finished()
        return False

    def on_load(wv, event):
        if event == WebKit2.LoadEvent.COMMITTED:
            done["committed"] = True
        if event != WebKit2.LoadEvent.FINISHED:
            return
        if serving:
            emit({"type": "url", "url": wv.get_uri()})
        if done["fired"]:
            return
        why, done["interrupted"] = done["interrupted"], None
        if why and not done["failed"]:
            GLib.timeout_add(500, interrupted, why)
            return
        finished()

    def finished() -> None:
        done["fired"] = True  # a page can fire FINISHED more than once (subframes); act once
        if done["failed"] and not serving:
            out.update(ok=False, error=done["failed"])
            Gtk.main_quit()
        elif serving:
            serve(Gdk, GLib, Gtk, WebKit2, view, emit, png)
        elif settle_ms > 0:
            GLib.timeout_add(settle_ms, act)
        else:
            act()

    view.connect("load-failed", on_failed)
    view.connect("load-changed", on_load)

    def timed_out() -> bool:
        if not (serving and done["fired"]):
            out.update(ok=False, error="timed out")
            Gtk.main_quit()
        return False

    GLib.timeout_add(int(req.get("timeout_ms", 20000)), timed_out)
    view.load_uri(str(req.get("url") or "about:blank"))
    Gtk.main()
    if serving and done["fired"]:
        emit({"type": "exit", "error": out.get("error")})
    else:
        emit(out)


def serve(Gdk, GLib, Gtk, WebKit2, view, emit, png) -> None:
    """The interactive session (action "serve"): stdin messages drive the view until "close" or end of input."""
    import io

    import cairo
    import gi

    gi.require_foreign("cairo", "Surface")
    gdk_input = Input(Gdk, GLib, view)
    cast = {"on": False, "busy": False, "last": b"", "interval": 200}

    def frame_done(wv, res) -> None:
        cast["busy"] = False
        try:
            surface = wv.get_snapshot_finish(res)
        except Exception:  # noqa: BLE001 - a frame missed while the page navigates
            return
        # a PNG at CSS pixels (cairo's own encoder; GdkPixbuf's JPEG runs a sandboxed loader process per image)
        alloc = view.get_allocation()
        small = cairo.ImageSurface(cairo.FORMAT_RGB24, alloc.width, alloc.height)
        cr = cairo.Context(small)
        cr.scale(alloc.width / max(1, surface.get_width()), alloc.height / max(1, surface.get_height()))
        cr.set_source_surface(surface, 0, 0)
        cr.paint()
        buf = io.BytesIO()
        small.write_to_png(buf)
        data = buf.getvalue()
        if data != cast["last"]:
            cast["last"] = data
            meta = {"deviceWidth": alloc.width, "deviceHeight": alloc.height}
            emit({"type": "frame", "format": "png", "data": base64.b64encode(data).decode(), "metadata": meta})

    def tick() -> bool:
        if not cast["on"]:
            return False
        if not cast["busy"]:
            cast["busy"] = True
            view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, frame_done)
        return True

    def answer(msg: dict, wv, res, kind: str) -> None:
        reply = {"type": "result", "id": msg.get("id")}
        try:
            if kind == "screenshot":
                reply = {"type": "screenshot", "id": msg.get("id"), "png_base64": png(wv.get_snapshot_finish(res))}
            elif msg.get("async"):
                reply.update(ok=True, result=wv.call_async_javascript_function_finish(res).to_string())
            else:
                reply.update(ok=True, result=wv.evaluate_javascript_finish(res).to_string())
        except Exception as e:  # noqa: BLE001 - the page's error goes back to the caller
            reply.update(ok=False, error=f"{type(e).__name__}: {e}")
        emit(reply)

    def handle(msg: dict) -> bool:
        kind = msg.get("type")
        if kind == "close":
            Gtk.main_quit()
        elif kind == "screencast":
            was, cast["on"] = cast["on"], bool(msg.get("on"))
            cast["last"] = b""  # a new viewer gets the current frame
            if cast["on"] and not was:
                GLib.timeout_add(cast["interval"], tick)
                tick()
        elif kind == "navigate" and str(msg.get("url") or "").startswith(("http://", "https://")):
            view.load_uri(str(msg["url"]))
        elif kind == "reload":
            view.reload()
        elif kind == "timezone" and msg.get("timezone"):
            os.environ["TZ"] = ZONE_SWAP["zone"] = str(msg["timezone"])  # new web processes inherit it
        elif kind == "evaluate":
            script = str(msg.get("script") or "")
            cb = lambda wv, res: answer(msg, wv, res, "evaluate")  # noqa: E731
            if msg.get("async"):
                view.call_async_javascript_function(script, -1, None, None, None, None, cb)
            else:
                view.evaluate_javascript(script, -1, None, None, None, cb)
        elif kind == "screenshot":
            region = WebKit2.SnapshotRegion.FULL_DOCUMENT if msg.get("full_page") else WebKit2.SnapshotRegion.VISIBLE
            view.get_snapshot(region, WebKit2.SnapshotOptions.NONE, None,
                              lambda wv, res: answer(msg, wv, res, "screenshot"))  # fmt: skip
        else:
            gdk_input.handle(msg)
        return False

    def read() -> None:  # a reader thread: GLib runs each message on the main loop
        for line in sys.stdin:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                GLib.idle_add(handle, msg)
        GLib.idle_add(lambda: Gtk.main_quit() or False)  # the caller went away

    threading.Thread(target=read, daemon=True).start()
    emit({"type": "started", "url": view.get_uri()})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        probe(sys.argv[2:])
    else:
        main()
