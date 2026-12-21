"""Fonts and screen: Windows' system fonts and system-ui, the font library alone for a device of another OS, the
class's reduced motion, selection colours, frame rate and keyboard under a foreign identity, one screen or the
device's several, and the screen's angle at the start."""

import base64
import json
from pathlib import Path

from lds.devicelab.report import _same, observed
from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.devicelab.validator import validate_snapshot
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
ALL = frozenset(emulation.NATIVE_FEATURES | emulation.BUILD_ONLY_FEATURES)
WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
MAC_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
WIN = {"user_agent": WIN_UA, "client_hints": {"platform": "Windows", "platform_version": "15.0.0"}}
MAC = {"user_agent": MAC_UA, "client_hints": {"platform": "macOS", "platform_version": "15.5.0"}}
SCREENS = [
    {"left": 0, "top": 0, "width": 1920, "height": 1080, "avail_left": 0, "avail_top": 0, "avail_width": 1920,
     "avail_height": 1032, "device_pixel_ratio": 1, "color_depth": 24, "label": "", "internal": False,
     "primary": True, "current": True},
    {"left": 1920, "top": 0, "width": 1280, "height": 1024, "avail_left": 1920, "avail_top": 0, "avail_width": 1280,
     "avail_height": 976, "device_pixel_ratio": 1.25, "color_depth": 24, "label": "DELL P1917S", "internal": False,
     "primary": False, "current": False},
]  # fmt: skip


def env(**kw) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig.model_validate(kw)


def switches(e: BrowserEnvironmentConfig, features=ALL) -> dict[str, str]:
    return {f[2:].partition("=")[0]: f.partition("=")[2] for f in emulation.native_flags(e, frozenset(features))}


def doc(name: str, changes: dict | None = None, add: dict | None = None) -> DeviceSnapshotDoc:
    d = json.loads((FIXTURES / f"{name}.json").read_text())
    for (cat, n), value in (changes or {}).items():
        next(o for o in d["observations"] if o["category"] == cat and o["name"] == n)["value"] = value
    for (cat, n), value in (add or {}).items():
        d["observations"].append({"category": cat, "name": n, "source": "test", "method": "api", "value": value,
                                  "status": "available", "note": ""})  # fmt: skip
    return DeviceSnapshotDoc.model_validate(d)


def host(features=ALL, fonts=("Arial", "Segoe UI"), library=("Arial", "Segoe UI")) -> HostInfo:
    build = {"id": "b", "version": "158.0.8127.88", "major": 158, "features": sorted(features)}
    return HostInfo("linux", build, True, set(fonts), library_families=set(library))


def plan(d: DeviceSnapshotDoc, h: HostInfo | None = None, fonts: bool = True):
    adapters = {"webgl": False, "audio": False, "fonts": fonts}
    cfg = {"webgl": {"identity": "host"}}
    p = LabProfileCreate.model_validate(
        {"name": "p", "source_snapshot_id": "s", "configuration_settings": cfg, "enabled_adapters": adapters}
    )
    r = resolve(p, {"s": d}, h or host())
    return r, {row.parameter: row for row in r.rows}


def test_windows_text_gets_segoe_ui_and_its_system_font_keywords():
    """System-ui is Segoe UI whatever the set has; font: menu, status-bar, small-caption are Segoe UI
    12px (or the capture's), only with Windows' text and a build with patch 0033's system_fonts."""
    win, mac = env(**WIN), env(**MAC)
    assert emulation.system_font_family(win, []) == "Segoe UI"
    assert switches(win)["lds-system-fonts"] == "menu:Segoe UI:12,small-caption:Segoe UI:12,status-bar:Segoe UI:12"
    assert "lds-system-fonts" not in switches(win, ALL - {"system_fonts"})  # an older build: no unknown switch
    assert "lds-system-fonts" not in switches(mac) and emulation.system_fonts(env()) is None
    caught = env(**WIN, system_fonts={"menu": {"family": "Yu Gothic UI", "size": 12.5}})
    assert switches(caught)["lds-system-fonts"].startswith("menu:Yu Gothic UI:12.5,small-caption:Segoe UI:12")
    for bad in ({"menu": {"family": "a,b", "size": 12}}, {"menu": {"family": "Segoe UI", "size": 0}},
                {"title": {"family": "Segoe UI", "size": 12}}):  # fmt: skip
        try:
            env(**WIN, system_fonts=bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_the_resolver_compares_the_system_font_keywords():
    keywords = {"caption": {"family": "Arial", "size": 16}, "menu": {"family": "Segoe UI", "size": 12},
                "status-bar": {"family": "Segoe UI", "size": 12}}  # fmt: skip
    r, rows = plan(doc("windows_chrome_nvidia", {("fonts", "families"): ["Arial", "Segoe UI"]},
                       {("fonts", "system_keywords"): keywords}))  # fmt: skip
    row = rows["fonts.system_font_sizes"]
    assert row.plan == "APPLY" and row.requested == keywords, row
    assert r.env is not None and r.env.system_fonts is not None and r.env.system_fonts["menu"].family == "Segoe UI"
    seen = doc("windows_chrome_nvidia", add={("fonts", "system_keywords"): {**keywords, "icon": {"family": "Arial",
                                                                                                "size": 16}}})
    assert observed(seen, row) == keywords and _same(row, observed(seen, row), seen, r.env, "158", None)
    # not captured: Chrome on Windows' defaults
    _, rows = plan(doc("windows_chrome_nvidia", {("fonts", "families"): ["Arial", "Segoe UI"]}))
    assert rows["fonts.system_font_sizes"].requested["menu"] == {"family": "Segoe UI", "size": 12}
    # a family the set lacks is not applied
    r, rows = plan(doc("windows_chrome_nvidia", {("fonts", "families"): ["Arial"]},
                       {("fonts", "system_keywords"): {"menu": {"family": "Tahoma", "size": 11}}}))  # fmt: skip
    assert rows["fonts.system_font_sizes"].plan == "UNSUPPORTED" and r.env.system_fonts is None
    assert "Segoe UI 12px" in rows["fonts.system_font_sizes"].reason  # what the launch's defaults show instead
    # Segoe UI is Windows' own family: applied without its file, as system-ui is (a Linux host's library may lack it)
    r, rows = plan(doc("windows_chrome_nvidia", {("fonts", "families"): ["Arial", "Segoe UI"]},
                       {("fonts", "system_keywords"): keywords}), host(fonts=("Arial",), library=("Arial",)))
    assert r.env.fonts.aliases["Segoe UI"] == "Arial"  # no file of its own: drawn at Arial's metrics
    assert rows["fonts.system_font_sizes"].plan == "APPLY" and r.env.system_fonts["menu"].family == "Segoe UI"


def test_a_closed_set_reads_the_fonts_windows_packages_share(monkeypatch):
    """On a Windows host DirectWrite lists Windows Terminal's Cascadia Code (a package's shared font, inbox on
    Windows 11) beside Windows\\Fonts and Chrome there finds it; a closed set reads that package's directory too
    (lds.platform.fontconfig.package_font_dirs), a library-only one none of this host's."""
    shared = str(Path("/pkgs/Microsoft.WindowsTerminal_1.25_x64__8wekyb3d8bbwe"))
    monkeypatch.setattr(emulation.platform_fontconfig, "package_font_dirs", lambda: (shared,))
    assert f"<dir>{shared}</dir>" in emulation.fontconfig_conf(["Cascadia Code"], None, cache=Path("/c"))
    alone = emulation.fontconfig_conf(["Cascadia Code"], Path("/lib"), cache=Path("/c"), library_only=True)
    assert f"<dir>{shared}</dir>" not in alone


def test_a_device_of_another_os_takes_the_font_library_alone():
    """A Windows device on this Linux host: its set, substitutes and fallback from the library, never this
    host's fonts (Times New Roman of a Windows host, Liberation Serif of a Linux one); FontSet.library_only keeps the
    host's directories out of the profile's fontconfig."""
    d = doc("windows_chrome_nvidia", {("fonts", "families"): ["Arial", "Segoe UI", "Times New Roman"]})
    r, rows = plan(d, host(fonts=("Arial", "Segoe UI", "Times New Roman", "Liberation Serif"), library=("Arial",)))
    assert r.env is not None and r.env.fonts is not None and r.env.fonts.library_only
    assert "Times New Roman" not in r.env.fonts.aliases or r.env.fonts.aliases["Times New Roman"] != "Liberation Serif"
    assert set(rows["fonts.missing"].source) >= {"Times New Roman"} and "font library" in rows["fonts.missing"].reason
    assert r.env.fonts.aliases["Segoe UI"] == "Arial"  # the library's Arial, never this host's Segoe UI
    lib = Path("/lib")  # \lib on Windows: the test compares what fontconfig_conf writes
    conf = emulation.fontconfig_conf(["Arial"], lib, cache=Path("/c"), library_only=True)
    assert not any(f"<dir>{x}</dir>" in conf for x in emulation.SYSTEM_FONT_DIRS) and f"<dir>{lib}</dir>" in conf
    closed = emulation.fontconfig_conf(["Arial"], lib, cache=Path("/c"))
    assert all(f"<dir>{x}</dir>" in closed for x in emulation.SYSTEM_FONT_DIRS)
    # without the host's rules a closed set keeps fontconfig's colour emoji preference (Segoe UI Emoji, not Symbol)
    assert emulation.COLOR_EMOJI in conf and emulation.COLOR_EMOJI in closed
    assert emulation.COLOR_EMOJI not in emulation.fontconfig_conf(["Arial"], None)  # the system rules have it


def test_a_macos_or_windows_set_falls_back_by_script_whatever_the_exits_language():
    """Under a Ukrainian exit fontconfig's fallback for "ש" (Chromium's FC_LANG, a string) was Arial, which
    has the Arabic mark of the probe's "שَ", not Arial Hebrew: Noto Sans Armenian and Myanmar went unseen. A macOS
    or Windows set's fallback requests sort as for English; CJK and emoji keep their language."""
    import ctypes
    import ctypes.util

    rule = emulation.SCRIPT_FALLBACK
    assert rule in emulation.fontconfig_conf(["Arial"], Path("/lib"), cache=Path("/c"), script_fallback=True)
    assert rule not in emulation.fontconfig_conf(["Arial"], Path("/lib"), cache=Path("/c"))
    lib = ctypes.util.find_library("fontconfig")
    if lib is None:
        return
    fc = ctypes.CDLL(lib)
    vp, cp = ctypes.c_void_p, ctypes.c_char_p
    fc.FcConfigCreate.restype, fc.FcPatternCreate.restype = vp, vp
    fc.FcConfigParseAndLoadFromMemory.argtypes = [vp, cp, ctypes.c_int]
    fc.FcPatternAddString.argtypes = [vp, cp, cp]
    fc.FcConfigSubstitute.argtypes = [vp, vp, ctypes.c_int]
    fc.FcPatternGetString.argtypes = [vp, cp, ctypes.c_int, ctypes.POINTER(cp)]
    config = fc.FcConfigCreate()
    assert fc.FcConfigParseAndLoadFromMemory(config, f"<fontconfig>{rule}</fontconfig>".encode(), 1)

    def lang(locale: str) -> str:
        p, v = fc.FcPatternCreate(), cp()
        fc.FcPatternAddString(p, b"lang", locale.encode())
        fc.FcConfigSubstitute(config, p, 0)
        fc.FcPatternGetString(p, b"lang", 0, ctypes.byref(v))
        return v.value.decode()

    assert [lang(x) for x in ("uk-UA", "sv-SE", "ja-JP", "zh-TW", "ko-KR", "und-zsye")] == [
        "en", "en", "ja-JP", "zh-TW", "ko-KR", "und-zsye"]  # fmt: skip


def test_a_request_without_a_family_gets_the_devices_last_resort_face():
    """A shared or service worker has no generic font settings, so Blink's font list there ends at the
    last-resort font, which asks the font service for the family "" (in-process: none). A closed set sorted that to any
    face, an emoji font among them, and 😃 in a worker's OffscreenCanvas was drawn with it instead of the page's colour
    fallback. A Windows set gives such a request Arial (DirectWrite has neither "" nor "Sans"), a Mac set Times; a
    request that names a family is left alone (no metric-compatible Arial for "Arimo")."""
    import ctypes
    import ctypes.util

    rule = emulation.default_family_rule("Arial")
    assert rule in emulation.fontconfig_conf(["Arial"], Path("/lib"), cache=Path("/c"), default_family="Arial")
    assert rule not in emulation.fontconfig_conf(["Arial"], Path("/lib"), cache=Path("/c"))
    assert rule not in emulation.fontconfig_conf(["Arial"], None, default_family="Arial")  # the system rules have one
    assert emulation.LAST_RESORT_FAMILY == {"win": "Arial", "mac": "Times"}
    lib = ctypes.util.find_library("fontconfig")
    if lib is None:
        return
    fc = ctypes.CDLL(lib)
    vp, cp = ctypes.c_void_p, ctypes.c_char_p
    fc.FcConfigCreate.restype, fc.FcPatternCreate.restype = vp, vp
    fc.FcConfigParseAndLoadFromMemory.argtypes = [vp, cp, ctypes.c_int]
    fc.FcPatternAddString.argtypes = [vp, cp, cp]
    fc.FcConfigSubstitute.argtypes = [vp, vp, ctypes.c_int]
    fc.FcPatternGetString.argtypes = [vp, cp, ctypes.c_int, ctypes.POINTER(cp)]
    config = fc.FcConfigCreate()
    assert fc.FcConfigParseAndLoadFromMemory(config, f"<fontconfig>{rule}</fontconfig>".encode(), 1)

    def families(*names: str) -> list[str]:
        p, out = fc.FcPatternCreate(), []
        for n in names:
            fc.FcPatternAddString(p, b"family", n.encode())
        fc.FcConfigSubstitute(config, p, 0)
        v = cp()
        while fc.FcPatternGetString(p, b"family", len(out), ctypes.byref(v)) == 0:
            out.append(v.value.decode())
        return out

    assert families("") == ["", "Arial"]  # the font service's request (std::string's data())
    assert families() == ["Arial"]  # in-process, no family at all
    assert families("Arimo") == ["Arimo"] and families("Sans") == ["Sans"]


async def test_the_library_families_are_those_fontconfigs_scan_of_it_lists(tmp_path, monkeypatch):
    """Windows' fontconfig scanned no file whose name the ANSI code page cannot spell while each file's own
    query read it, so a report said "all families are on the font library" of four Hiragino families no page had. The
    library's families are what fontconfig lists from its directory, one listing with its script fonts."""
    from lds.devicelab import fonts
    from lds.platform import fontconfig

    lib = fonts.FontLibrary(tmp_path)
    (lib.dir / "ヒラギノ角ゴシック W3.ttc").write_bytes(b"ttcf")  # on disk; the scan below lists no face of it
    calls: list[str] = []

    async def run(*argv: str, env: dict[str, str] | None = None) -> tuple[int, str]:
        calls.append(argv[0])
        return 0, ("/x/Arial.ttf\tArial\tFalse\t20-7e\n"
                   "/x/Hiragino.ttc\tHiragino Sans GB,冬青黑体简体中文\tFalse\t20-7e 3042\n")  # fc-list's file first

    monkeypatch.setattr(fonts, "_run", run)
    monkeypatch.setattr(fontconfig, "available", lambda tool: True)
    assert await lib.library_families() == {"Arial", "Hiragino Sans GB", "冬青黑体简体中文"}
    assert (await lib.script_fonts(library_only=True))["hiragana"] == ["Hiragino Sans GB"] and calls == ["fc-list"]


def test_a_foreign_identity_takes_its_class_not_this_hosts_session():
    """An RDP session's reduced motion and 32 Hz, this host's keyboard and Chromium's selection colour never
    reach a Windows or macOS identity; this host's own identity keeps them."""
    win, mac, own = env(**WIN), env(**MAC), env()
    stock = lambda e: emulation.chromium_flags(e, ALL)  # noqa: E731
    assert "--force-prefers-no-reduced-motion" in stock(win) and "--force-prefers-no-reduced-motion" in stock(mac)
    assert not any("reduced-motion" in f for f in stock(own))
    assert "--force-prefers-reduced-motion" in stock(env(**WIN, reduced_motion="reduce"))
    assert switches(win)["lds-frame-rate"] == "60" and "lds-frame-rate" not in switches(own)
    assert switches(env(**WIN, max_fps=120))["lds-frame-rate"] == "120"
    layout = lambda e: json.loads(base64.b64decode(switches(e)["lds-keyboard-layout"]))  # noqa: E731
    assert layout(win)["IntlBackslash"] == "\\" and layout(mac)["IntlBackslash"] == "§" and len(layout(mac)) == 48
    assert emulation.keyboard_layout(own) != layout(mac)  # this host's OS's layout of the language
    colors = json.loads(base64.b64decode(switches(mac)["lds-system-colors"]))
    assert colors["light"]["highlight"] == "80bcfe99" and colors["dark"]["highlight"] == "b3d7ffcc"
    # a Windows identity on a Mac host: never AppKit's black text on b3d7ff
    colors = json.loads(base64.b64decode(switches(win)["lds-system-colors"]))
    assert {k: colors["light"][k] for k in ("highlighttext", "selecteditem", "selecteditemtext")} == {
        "highlighttext": "ffffffff", "selecteditem": "1967d2ff", "selecteditemtext": "ffffffff"}
    assert colors["dark"]["highlighttext"] == "ffffffff"
    # Device Lab: the device's reduced motion, else no-preference
    _, rows = plan(doc("windows_chrome_nvidia", {("browser", "reduced_motion"): True}), fonts=False)
    assert rows["browser.reduced_motion"].requested is True
    r, rows = plan(doc("windows_chrome_nvidia", {("browser", "reduced_motion"): None}), fonts=False)
    assert rows["browser.reduced_motion"].requested is False and r.env.reduced_motion == "no-preference"
    # and its colour scheme (a dark MacBook's session must not be light: pages count a light scheme as a headless hint)
    r, rows = plan(doc("windows_chrome_nvidia", {("browser", "color_scheme"): "dark"}), fonts=False)
    assert rows["browser.color_scheme"].requested == "dark" and r.env.color_scheme == "dark"
    assert switches(r.env)["lds-color-scheme"] == "dark"
    r, rows = plan(doc("windows_chrome_nvidia", {("browser", "color_scheme"): None}), fonts=False)
    assert rows["browser.color_scheme"].plan == "NOT_REQUESTED" and r.env.color_scheme is None


def test_one_screen_or_the_devices_several_and_the_angle_at_the_start():
    """isExtended false with --lds-screen (row display.extended); the device's screens from
    getScreenDetails() (--lds-screens, display.screens); a captured angle turns --lds-screen to angle 0."""
    _, rows = plan(doc("windows_chrome_nvidia"), fonts=False)
    assert rows["display.extended"].requested is False and rows["display.extended"].plan == "APPLY"
    assert rows["display.extended"].accuracy == "bit_exact"
    d = doc("windows_chrome_nvidia", {("display", "extended"): True}, {("display", "screens"): SCREENS})
    r, rows = plan(d, fonts=False)
    assert rows["display.extended"].requested is True and rows["display.screens"].requested == SCREENS
    assert rows["display.extended"].accuracy == rows["display.screens"].accuracy == "bit_exact"
    # the page's dpr 1 is the plan's 1.0: compared by value, not by text (a Device Lab session's display.screens)
    assert str(rows["display.screens"].requested[0]["device_pixel_ratio"]) == "1.0"
    assert _same(rows["display.screens"], SCREENS, d, r.env, "158", None)
    assert not _same(rows["display.screens"], SCREENS[:1], d, r.env, "158", None)
    assert r.env is not None and r.env.screens is not None and len(r.env.screens) == 2
    doc_ = json.loads(base64.b64decode(switches(r.env)["lds-screens"]))
    assert doc_[1] == {"x": 1920, "y": 0, "w": 1280, "h": 1024, "ax": 1920, "ay": 0, "aw": 1280, "ah": 976,
                       "dpr": 1.25, "depth": 24, "label": "DELL P1917S", "internal": False, "primary": False,
                       "current": False}  # fmt: skip
    # several screens without their capture, or a build without the patch: one screen, honestly UNSUPPORTED
    _, rows = plan(doc("windows_chrome_nvidia", {("display", "extended"): True}), fonts=False)
    assert rows["display.extended"].plan == "UNSUPPORTED" and "display.screens" not in rows
    _, rows = plan(d, host(ALL - {"screens"}), fonts=False)
    assert rows["display.extended"].plan == "UNSUPPORTED"
    assert rows["display.extended"].accuracy is None
    # the window on a monitor left of the primary: an X screen starts at 0,0, so a Linux host shows one screen at 0,0
    # with the window on it, honestly UNSUPPORTED (Xvfb gave outerWidth 0); Windows and macOS place it
    left = [{**SCREENS[0], "current": False}, {**SCREENS[0], "left": -1920, "avail_left": -1920, "primary": False}]
    at = {("display", "avail_left"): -1920, ("display", "screen_x"): -1920, ("display", "extended"): True}
    d = doc("windows_chrome_nvidia", at, {("display", "screens"): left})
    r, rows = plan(d, fonts=False)
    assert {rows[p].plan for p in ("display.avail", "display.outer", "display.screens", "display.extended")} == {
        "UNSUPPORTED"} and "0x0" in rows["display.outer"].reason  # fmt: skip
    assert all("Windows or macOS" in rows[p].alternative for p in ("display.avail", "display.outer", "display.screens",
                                                                   "display.extended"))  # fmt: skip
    assert r.env.screens is None and r.env.screen_avail is None
    # the device's window size at the shown screen's available corner (Windows' taskbar class at 0,0): on its screen
    assert r.env.window is not None and (r.env.window.x, r.env.window.y) == (0, 0)
    assert r.env.window.width <= r.env.screen.width and r.env.window.height <= r.env.screen.height
    r, rows = plan(d, HostInfo("windows", host().build, True, {"Arial"}), fonts=False)
    assert (r.env.window.x, r.env.screen_avail.x, rows["display.screens"].plan) == (-1920, -1920, "APPLY")
    # a phone captured in landscape at 90 degrees: --lds-screen at angle 0 (portrait), turned by the switch
    phone = env(user_agent=WIN_UA, screen={"width": 915, "height": 412}, screen_rotation=90)
    s = switches(phone)
    assert (s["lds-screen"], s["lds-screen-rotation"]) == ("412x915", "90")
    assert switches(phone, ALL - {"screen_rotation"})["lds-screen"] == "915x412"
    # a desktop monitor at 180 or 270 is primary, as stock desktop Chrome 158 reports it; a phone's 180 is secondary
    _, rows = plan(doc("windows_chrome_nvidia", {("display", "orientation_angle"): 180}), fonts=False)
    assert rows["display.orientation_angle"].requested == 180
    assert (rows["display.orientation"].requested, rows["display.orientation"].reason.endswith("0")) == (
        "landscape-primary", True)  # fmt: skip
    _, rows = plan(doc("android_chrome", {("display", "orientation_angle"): 180}), fonts=False)
    assert rows["display.orientation"].requested == "portrait-secondary"
    _, rows = plan(doc("windows_chrome_nvidia", {("display", "orientation_angle"): 180}), host(ALL - {"screen_rotation"}),
                   fonts=False)  # fmt: skip
    assert rows["display.orientation_angle"].plan == "UNSUPPORTED"


async def test_only_a_phones_screen_turns(tmp_path):
    """the rotate command turned a desktop's view too (innerWidth 1800 beyond outerWidth 1080)."""
    import pytest

    from lds.core.errors import LdsError
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    def host_of(environment):
        spec = RuntimeSpec(profile_id="p", chrome_path="/bin/false", args=[], env={"TMPDIR": str(tmp_path)},
                           user_data_dir="/x", lock_path="/x", log_dir="/x", socket_path="/nonexistent/s",
                           status_path="/x", environment=environment, native_features=["screen_rotation"])  # fmt: skip
        return RuntimeHost(spec, install_signal_handlers=False)

    desktop = host_of({**WIN, "screen": {"width": 1920, "height": 1080}})
    with pytest.raises(LdsError) as e:
        await desktop.m_screen_rotate({"angle": 90})
    assert e.value.code == "not_supported" and "desktop" in e.value.message


def test_collector_1_12_names_are_not_asked_of_an_older_capture():
    issues = {(i.code, i.parameter) for i in validate_snapshot(doc("windows_chrome_nvidia")).issues}
    assert not any(p in ("fonts.system_keywords", "display.screens") for _c, p in issues), issues
    row = ExpectedRow(adapter="fonts", parameter="fonts.system_font_sizes", requested={"menu": {}}, plan="APPLY")
    assert observed(doc("windows_chrome_nvidia"), row) is None


async def test_the_librarys_windows_files_have_the_families_directwrite_gives_them(tmp_path, monkeypatch):
    """Chrome on Windows (11) finds a variable font's
    instances by DirectWrite's names ("Segoe UI Variable Display", "Sitka Small") and never its typographic family
    ("Segoe UI Variable", "Sitka"); the library's Windows files list those names, as the launch's scan rules give them,
    so a Windows identity's set off Windows has them; another OS's file keeps fontconfig's own."""
    from lds.devicelab import fonts
    from lds.platform import fontconfig

    lib = fonts.FontLibrary(tmp_path)
    monkeypatch.setattr(fonts, "platforms", lambda _d: {"SegUIVar.ttf": ("windows", "explicit"),
                                                        "SitkaVF.ttf": ("windows", "explicit"),
                                                        "Other.ttf": ("macos", "explicit")})  # fmt: skip

    async def run(*argv: str, env: dict[str, str] | None = None) -> tuple[int, str]:
        if argv[2] == "%{file}\t%{family}\t%{color}\t%{charset}\n":
            return 0, ("/x/SegUIVar.ttf\tSegoe UI Variable\tFalse\t20-7e\n"
                       "/x/SitkaVF.ttf\tSitka,Sitka Text\tFalse\t20-7e\n"
                       "/x/Other.ttf\tOther\tFalse\t20-7e\n")  # fmt: skip
        return 0, ("/x/SegUIVar.ttf|Segoe UI Variable|Regular|False\n/x/SegUIVar.ttf|Segoe UI Variable|Light Small|True\n"
                   "/x/SegUIVar.ttf|Segoe UI Variable|Semibold Display|True\n/x/SegUIVar.ttf|Segoe UI Variable|Text|True\n"
                   "/x/SitkaVF.ttf|Sitka,Sitka Text|Text|False\n/x/SitkaVF.ttf|Sitka,Sitka Text|Small Bold|True\n"
                   "/x/SitkaVF.ttf|Sitka,Sitka Text|Text|True\n/x/Other.ttf|Other|Bold Display|True\n")  # fmt: skip

    monkeypatch.setattr(fonts, "_run", run)
    monkeypatch.setattr(fontconfig, "available", lambda tool: True)
    assert await lib.library_families() == {"Segoe UI Variable Display", "Segoe UI Variable Small",
                                            "Segoe UI Variable Text", "Sitka Text", "Sitka Small", "Other"}  # fmt: skip
