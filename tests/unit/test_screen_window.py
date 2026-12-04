"""A device's screen, window, inputs and keyboard without a browser (patches 0041-0043): the
launch switches of a phone, a desktop and a touch laptop, what the resolver plans from a collector 1.3.0 capture (and
from an older one), the validator's mechanisms and accuracy, and the report's comparisons."""

import base64
import json
from pathlib import Path

from lds.devicelab.report import _same, observed
from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import NATIVE, PATCHED, UNSUPPORTED, Context, validate

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
ALL = frozenset(emulation.NATIVE_FEATURES | emulation.BUILD_ONLY_FEATURES)
ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile Safari/537.36"
)
PHONE = {"user_agent": ANDROID_UA, "client_hints": {"platform": "Android", "mobile": True},
         "screen": {"width": 412, "height": 915}, "viewport": {"width": 412, "height": 839}, "mobile": True}  # fmt: skip


def env(**kw) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig.model_validate(kw)


def switches(e: BrowserEnvironmentConfig, features=ALL) -> dict[str, str]:
    return {f[2:].partition("=")[0]: f.partition("=")[2] for f in emulation.native_flags(e, frozenset(features))}


def test_an_android_phone_gets_its_toolbar_keyboard_lock_touches_and_keys():
    s = switches(env(**PHONE))
    assert {k: s[k] for k in ("lds-browser-controls", "lds-virtual-keyboard", "lds-touch-input",
                              "lds-keyboard-layout")} == {"lds-browser-controls": "56", "lds-virtual-keyboard": "300",
                                                          "lds-touch-input": "12,0.45,0,80",
                                                          "lds-keyboard-layout": "none"}  # fmt: skip
    assert {"lds-orientation-lock", "lds-soft-keyboard", "lds-mobile"} <= set(s)
    assert "lds-screen-avail" not in s  # the whole screen: nothing to pass
    own = env(**PHONE, browser_controls=48, touch_input={"radius": 10, "force": 0.3, "offset_y": 100})
    assert switches(own)["lds-touch-input"] == "10,0.3,0,100" and switches(own)["lds-browser-controls"] == "48"
    # the touch's view origin: the status bar and the top toolbar only, lvh - svh also counts Chrome's bottom bars
    assert switches(env(**PHONE, browser_controls=140))["lds-touch-input"] == "12,0.45,0,80"  # a Pixel 9a's 140
    assert switches(env(**PHONE, browser_controls=48))["lds-touch-input"] == "12,0.45,0,72"
    # without a build feature its switch is never passed (the browser would refuse an unknown one)
    assert not {"lds-browser-controls", "lds-soft-keyboard"} & set(
        switches(env(**PHONE), ALL - {"browser_controls", "soft_keyboard"})
    )
    # a phone of another platform: no Android toolbar, lock or keyboard events; still a touch screen
    ios = env(**{**PHONE, "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15",
                 "client_hints": None})  # fmt: skip
    assert set(switches(ios)) & {"lds-browser-controls", "lds-orientation-lock", "lds-soft-keyboard"} == set()
    assert switches(ios)["lds-touch-input"] == "12,0.45,0,24" and "lds-keyboard-layout" not in switches(ios)


def test_a_desktop_gets_its_area_label_window_and_layout():
    e = env(screen={"width": 1470, "height": 956}, viewport={"width": 1470, "height": 752},
            screen_avail={"x": 0, "y": 37, "width": 1470, "height": 833}, screen_label="Встроенный дисплей Retina",
            screen_internal=True, window={"x": 0, "y": 37, "width": 1470, "height": 833},
            keyboard_layout={"KeyY": "z", "Semicolon": "ö"})  # fmt: skip
    s = switches(e)
    assert s["lds-screen-avail"] == "0,37,1470,833" and "lds-screen-internal" in s
    assert base64.b64decode(s["lds-screen-label"]).decode() == "Встроенный дисплей Retina"
    assert json.loads(base64.b64decode(s["lds-keyboard-layout"])) == {"KeyY": "z", "Semicolon": "ö"}
    assert not {"lds-touch-input", "lds-browser-controls", "lds-soft-keyboard"} & set(s)
    flags = emulation.chromium_flags(e)
    assert "--window-size=1470,833" in flags and "--window-position=0,37" in flags  # the outer window, not the view
    assert not any(f.startswith("--blink-settings") for f in flags)  # the host's mouse: a fine pointer that hovers
    assert "lds-screen-avail" not in switches(env(screen={"width": 1470, "height": 956}))  # no area: the whole screen


def test_a_desktop_window_has_its_browsers_frame():
    """LD8: --window-size was the viewport, so outerWidth/outerHeight equalled innerWidth/innerHeight (headless
    Chrome's trait) in 7 of 9 runs. A desktop without a window, or with one only its page's size,
    gets its OS's frame at the available area's corner, within that area and never under the viewport; a framed window
    and fullscreen (the viewport the screen) stay; a phone's window is its screen."""
    win = {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "client_hints": {"platform": "Windows"},
           "screen": {"width": 1920, "height": 1080}}  # fmt: skip
    small = env(**win, viewport={"width": 1280, "height": 720})
    assert emulation.desktop_window(small).model_dump() == {"x": 0, "y": 0, "width": 1296, "height": 815}
    assert "--window-size=1296,815" in emulation.chromium_flags(small)
    full = emulation.desktop_window(env(**win, viewport={"width": 1920, "height": 960}))
    assert full.model_dump() == {"x": 0, "y": 0, "width": 1920, "height": 1032}  # above Windows 11's taskbar
    mac = {"platform": "MacIntel", "screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 835},
           "screen_avail": {"x": 0, "y": 0, "width": 1470, "height": 923}}  # fmt: skip
    for frameless in (mac, {**mac, "window": {"x": 0, "y": 121, "width": 1470, "height": 835}}):
        assert emulation.desktop_window(env(**frameless)).model_dump() == {"x": 0, "y": 0, "width": 1470, "height": 923}
    framed = {"x": 736, "y": 33, "width": 734, "height": 833}
    assert emulation.desktop_window(env(**{**mac, "window": framed})).model_dump() == framed
    shown = env(**{**mac, "viewport": mac["screen"], "window": {"x": 0, "y": 0, **mac["screen"]}})  # fullscreen
    assert emulation.desktop_window(shown).height == 956
    assert emulation.desktop_window(env(**PHONE)) is None
    assert emulation.desktop_window(env(viewport={"width": 1280, "height": 720})) is None  # no OS: the stock size


def test_the_page_sits_in_the_window_where_the_oses_chrome_has_it():
    """On a Linux host a mousemove's screenX - clientX was screenX (Linux's frame has no side border),
    on Windows it is screenX + 8. --lds-view-offset (patch 0041) gives the page's place in the OS's frame: Windows'
    8 px sides and its tab strip above, a Mac's bars above only; none for a phone or without a viewport."""
    win = {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "client_hints": {"platform": "Windows"},
           "screen": {"width": 1920, "height": 1080}}  # fmt: skip
    small = env(**win, viewport={"width": 1280, "height": 720})
    assert emulation.view_offset(small) == (8, 87)
    assert emulation.view_offset(env(**win, viewport={"width": 1920, "height": 960})) == (0, 72)  # the area's width
    mac = env(platform="MacIntel", screen={"width": 1470, "height": 956}, viewport={"width": 1470, "height": 835},
              screen_avail={"x": 0, "y": 0, "width": 1470, "height": 923})  # fmt: skip
    assert emulation.view_offset(mac) == (0, 88)
    assert emulation.view_offset(env(**PHONE)) is None and emulation.view_offset(env(**win)) is None
    assert "--lds-view-offset=8,87" in emulation.native_flags(small, frozenset({"screen", "view_offset"}))
    assert not any("view-offset" in f for f in emulation.native_flags(small, frozenset({"screen"})))


def test_a_capture_without_browser_bars_plans_its_page_in_the_oses_frame():
    """LD8 in the Device Lab: a desktop capture whose outer size is its inner size outside fullscreen plans
    the page in its OS's frame within the available area (window_frame, plausible); a framed window stays the
    device's, bit for bit."""
    doc = fixture("windows_chrome_nvidia")
    framed = plan(doc)[1]["display.outer"]
    assert framed.requested == {"x": 0, "y": 0, "width": 1920, "height": 1032} and framed.plan == "APPLY"
    for o in doc["observations"]:
        if (o["category"], o["name"]) == ("display", "outer_height"):
            o["value"] = 945
    r, rows = plan(doc)
    want = {"x": 0, "y": 0, "width": 1920, "height": 1032}  # 945 + 95 above the 48 px taskbar: the area's height
    outer = rows["display.outer"]
    assert outer.requested == want and "headless" in outer.reason
    assert (outer.mechanism, outer.accuracy) == ("NATIVE", "plausible") and framed.accuracy == "bit_exact"
    assert r.env.window.model_dump() == want and emulation.desktop_window(r.env).model_dump() == want


def test_pointer_and_hover_follow_the_inputs(linux_host):
    phone = emulation.pointer_settings(env(**PHONE))
    assert phone == emulation.TOUCH_SETTINGS  # a touch screen alone: coarse, no hover
    laptop = emulation.pointer_settings(env(touch=True, max_touch_points=10))
    assert laptop == "primaryPointerType=4,availablePointerTypes=6,primaryHoverType=2,availableHoverTypes=3"
    pen = emulation.pointer_settings(env(pointer="fine", hover=False, any_pointer=["fine"], any_hover=False))
    assert pen == "primaryPointerType=4,availablePointerTypes=4,primaryHoverType=1,availableHoverTypes=1"
    assert emulation.pointer_settings(env()) is None
    assert emulation.chromium_flags(env(pointer="coarse", hover=False))[-1].startswith("--blink-settings=primary")


def test_desktop_templates_have_a_mouse_on_a_host_without_one():
    """A Windows console without a mouse gave the desktop-windows profile pointer none
    and hover none; the desktop templates set a mouse's fine pointer and hover by the switch Device Lab uses."""
    import yaml

    mouse = "primaryPointerType=4,availablePointerTypes=4,primaryHoverType=2,availableHoverTypes=2"
    for name in ("desktop-windows", "desktop-macos", "desktop-linux"):
        doc = yaml.safe_load((FIXTURES.parents[2] / "config" / "templates" / f"{name}.yaml").read_text())
        e = env(**doc["environment"])
        assert emulation.pointer_settings(e) == mouse, name
        assert any(f.startswith(f"--blink-settings={mouse}") for f in emulation.chromium_flags(e)), name


def test_the_schema_refuses_what_the_patches_refuse():
    import pytest
    from pydantic import ValidationError

    for bad in ({"screen_label": "a\nb"}, {"screen_label": "x" * 129}, {"keyboard_layout": {"Key A": "a"}},
                {"keyboard_layout": {"KeyA": "a" * 17}}, {"touch_input": {"radius": 0, "force": 0.5}},
                {"browser_controls": 0}, {"any_pointer": ["mouse"]}):  # fmt: skip
        with pytest.raises(ValidationError):
            BrowserEnvironmentConfig.model_validate(bad)


def host(features=ALL) -> HostInfo:
    return HostInfo(host_os="linux", build={"id": "b", "version": "157.0.8103.78", "major": 157,
                                            "features": sorted(features)}, pulseaudio=True,
                    font_families=set())  # fmt: skip


def plan(doc: dict, features=ALL):
    d = DeviceSnapshotDoc.model_validate(doc)
    profile = LabProfileCreate.model_validate(
        {"name": "p", "source_snapshot_id": "s", "enabled_adapters": {"webgl": False, "audio": False, "fonts": False}}
    )
    r = resolve(profile, {"s": d}, host(features))
    return r, {row.parameter: row for row in r.rows}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def test_an_android_capture_plans_the_phones_window_toolbar_touch_and_layout():
    r, rows = plan(fixture("android_chrome"))
    assert r.env is not None
    want = {"display.outer": ("mobile_window", "bit_exact"), "display.viewport_units": ("PATCHED", "class"),
            "browser.tap": ("PATCHED", "class"), "browser.keyboard_layout": ("PATCHED", "bit_exact"),
            "display.avail": ("PATCHED", "bit_exact"), "browser.any_pointer": ("NATIVE", "bit_exact")}  # fmt: skip
    for parameter, (_how, acc) in want.items():
        row = rows[parameter]
        assert row.plan == "APPLY" and row.accuracy == acc, row
    assert rows["display.outer"].requested == {"x": 0, "y": 0, "width": 412, "height": 915}
    assert rows["display.viewport_units"].requested == {"svh": 839, "lvh": 895, "dvh": 839}
    assert r.env.touch_input is not None and r.env.touch_input.offset_y == 76 and r.env.browser_controls == 56
    assert rows["display.virtual_keyboard"].plan == "INFO" and rows["display.orientation_lock"].plan == "INFO"
    assert rows["display.orientation"].requested == "portrait-primary" and rows["display.orientation"].plan == "APPLY"
    # a build without patches 0041-0043: those rows are UNSUPPORTED and their values leave the env
    r2, rows2 = plan(fixture("android_chrome"), ALL - {"mobile_window", "browser_controls", "touch_input",
                                                       "keyboard_layout"})  # fmt: skip
    for parameter in ("display.outer", "display.viewport_units", "browser.tap", "browser.keyboard_layout"):
        assert rows2[parameter].plan == "UNSUPPORTED", rows2[parameter]
    assert r2.env is not None and r2.env.touch_input is None and r2.env.keyboard_layout is None


def test_an_older_capture_places_the_area_and_window_honestly():
    doc = fixture("windows_chrome_nvidia")
    doc["observations"] = [o for o in doc["observations"]
                           if o["name"] not in ("avail_left", "avail_top", "screen_x", "screen_y")]  # fmt: skip
    _r, rows = plan(doc)
    assert rows["display.avail"].requested == {"x": 0, "y": 0, "width": 1920, "height": 1032}
    assert rows["display.avail"].accuracy == "plausible" and "not captured" in rows["display.avail"].reason
    assert rows["display.outer"].accuracy == "plausible" and rows["display.outer"].requested["y"] == 0
    full, rows_full = plan(fixture("windows_chrome_nvidia"))
    assert rows_full["display.avail"].accuracy == "bit_exact" and rows_full["display.outer"].accuracy == "bit_exact"
    assert full.env is not None and full.env.window is not None and full.env.window.height == 1032
    assert rows_full["display.screen_label"].plan == "NOT_REQUESTED"  # behind a permission the capture never asks
    # no area captured at all: a Windows PC's class (above its taskbar), checked against the session as planned
    doc["observations"] = [o for o in doc["observations"] if not o["name"].startswith("avail_")]
    bare, rows_bare = plan(doc)
    row = rows_bare["display.avail"]
    assert (row.plan, row.mechanism, row.accuracy) == ("APPLY", PATCHED, "plausible"), row
    assert row.requested == {"x": 0, "y": 0, "width": 1920, "height": 1032} and "not captured" in row.reason
    assert bare.env is not None and bare.env.screen_avail is None  # the class's at launch, never stored as captured


def test_the_validator_names_the_mechanism_and_warns_without_the_patches():
    phone = env(**PHONE)
    ok = validate(phone, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                                 build_patch={"features": sorted(ALL)}))  # fmt: skip
    for key in ("mobile_window", "browser_controls", "virtual_keyboard", "orientation_lock", "touch_input",
                "soft_keyboard", "keyboard_layout"):  # fmt: skip
        assert ok.params[key] == PATCHED, key
    assert ok.params["pointer"] == NATIVE and ok.accuracy["touch_input"] == "plausible"  # the class fingertip
    old = validate(phone, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                                  build_patch={"features": ["screen", "viewport"]}))  # fmt: skip
    assert old.params["touch_input"] == UNSUPPORTED
    warn = next(i for i in old.issues if i["code"] == "screen_window_unsupported")
    assert "outerWidth/outerHeight stay the viewport" in warn["message"] and "keyCode" in warn["message"]


HOST_KEYS = ("screen_avail", "screen_label", "screen_internal", "window", "keyboard_layout", "system_colors")


def test_a_desktop_left_to_the_host_states_no_accuracy_it_did_not_measure():
    """Nothing captured: the X keyboard map, the whole Xvfb screen, the host's label and the build's system colors are
    this machine's, not the device's (no accuracy); a window is the viewport in its OS's frame and a Windows PC's area
    the class's (above its taskbar), both plausible; a phone states one accuracy per surface."""
    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                  build_patch={"features": sorted(ALL)})  # fmt: skip
    screen = {"screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 832}}
    mac = env(user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/157.0.0.0 Safari/537.36", client_hints={"platform": "macOS", "platform_version": "15.5.0"},
              **screen)  # fmt: skip
    win = env(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/157.0.0.0 Safari/537.36", client_hints={"platform": "Windows", "platform_version": "19.0.0"},
              **screen)  # fmt: skip
    for e in (mac, win):
        r = validate(e, ctx)
        for key in HOST_KEYS[1:]:
            # Chrome's Windows palette and macOS's selection, the keyboard of the OS (the layout of the profile's
            # language in Windows' own tables; a US Mac keyboard): the class's
            if key in ("system_colors", "keyboard_layout"):
                assert (r.params[key], r.accuracy[key]) == ("NATIVE (LDS patch)", "class"), (key, r.params[key])
                continue
            if key == "window":  # LD8: the viewport in its OS's browser frame, not this host's bare viewport
                assert (r.params[key], r.accuracy[key]) == ("NATIVE", "plausible"), (key, r.params[key])
                continue
            assert r.params[key].startswith("NONE (") and key not in r.accuracy, (key, r.params[key])
        assert "bit_exact" not in {r.accuracy.get(k) for k in HOST_KEYS}
    assert validate(mac, ctx).params["screen_avail"].startswith("NONE (") and "screen_avail" not in validate(
        mac, ctx).accuracy  # fmt: skip
    w = validate(win, ctx)
    assert (w.params["screen_avail"], w.accuracy["screen_avail"]) == (PATCHED, "plausible")
    assert switches(win)["lds-screen-avail"] == "0,0,1470,908"  # Windows 11's 48 px taskbar at the bottom
    win10 = env(**{**win.model_dump(exclude_none=True), "client_hints": {"platform": "Windows",
                                                                         "platform_version": "10.0.0"}})  # fmt: skip
    assert switches(win10)["lds-screen-avail"] == "0,0,1470,916"
    # captured values are the device's own
    own = validate(env(**{**mac.model_dump(exclude_none=True), "keyboard_layout": {"KeyA": "a"},
                          "screen_avail": {"x": 0, "y": 37, "width": 1470, "height": 919},
                          "system_colors": {"light": {"canvas": "ffffffff"}}}), ctx)  # fmt: skip
    for key in ("keyboard_layout", "screen_avail", "system_colors"):
        assert (own.params[key], own.accuracy[key]) == (PATCHED, "bit_exact"), key
    # a phone: Android's whole screen and empty layout map are the class's, its window the screen, one fingertip
    p = validate(env(**PHONE), ctx)
    assert (p.accuracy["screen_avail"], p.accuracy["keyboard_layout"], p.accuracy["window"]) == (
        "plausible", "class", "bit_exact")  # fmt: skip
    assert p.accuracy["touch_input"] == "plausible" and "touch_input_class" not in p.params


def test_the_report_compares_units_taps_and_window_as_pages_measure_them():
    doc = DeviceSnapshotDoc.model_validate(fixture("android_chrome"))
    e = BrowserEnvironmentConfig()
    units = ExpectedRow(adapter="display", parameter="display.viewport_units", source=None,
                        requested={"svh": 839, "lvh": 895, "dvh": 839}, plan="APPLY")  # fmt: skip
    assert _same(units, {"svh": 839.24, "lvh": 895.24, "dvh": 839.24}, doc, e, "157", None)
    assert not _same(units, {"svh": 839.24, "lvh": 839.24, "dvh": 839.24}, doc, e, "157", None)
    tap = ExpectedRow(adapter="browser", parameter="browser.tap", source=None, plan="APPLY",
                      requested={"pointer_type": "touch", "width": 22.86, "height": 22.86, "pressure": 0.42,
                                 "offset_x": 0, "offset_y": 76})  # fmt: skip
    seen = {"pointer_type": "touch", "width": 22.8600006, "height": 22.8600006, "pressure": 0.41999998,
            "offset_x": 0, "offset_y": 76}  # fmt: skip
    assert _same(tap, seen, doc, e, "157", None) and not _same(tap, {**seen, "pointer_type": "mouse"}, doc, e, "157",
                                                               None)  # fmt: skip
    outer = ExpectedRow(adapter="display", parameter="display.outer", source=None, plan="APPLY", requested={})
    assert observed(doc, outer) == {"x": 0, "y": 0, "width": 412, "height": 915}


def test_a_headless_screen_on_windows_is_physical_pixels_at_the_profiles_scale(monkeypatch):
    """Windows' headless screen is a monitor in pixels: the profile's 1470x956 DIPs at 2x are 2940x1912 there, and the
    scale is the screen's (no --force-device-scale-factor, which divides once more); Linux's are DIPs."""
    import sys

    phone = env(screen={"width": 412, "height": 915}, device_scale_factor=2.625)
    monkeypatch.setattr(sys, "platform", "linux")
    assert emulation.headless_screen_flag(phone) == ["--screen-info={412x915}"]
    monkeypatch.setattr(sys, "platform", "win32")
    assert emulation.forced_scale_in_headless(phone)
    assert emulation.headless_screen_flag(phone) == ["--screen-info={1082x2402 devicePixelRatio=2.625}"]
    # macOS: pixels too, its scale is 1 or 2 only, so --force-device-scale-factor stays and divides them back
    monkeypatch.setattr(sys, "platform", "darwin")
    assert not emulation.forced_scale_in_headless(phone)
    assert emulation.headless_screen_flag(phone) == ["--screen-info={1081x2401}"]
    monkeypatch.setattr(sys, "platform", "win32")
    flat = env(screen={"width": 1920, "height": 1080})
    assert not emulation.forced_scale_in_headless(flat) and emulation.headless_screen_flag(flat) == [
        "--screen-info={1920x1080}"
    ]


def test_a_phones_view_is_its_screens_pixels():
    """Patch 0130: Chrome on Android lays out in the screen's pixels, a Pixel 9a's view 1080x1915 at 2.625
    (visualViewport 411.43x729.52 CSS px); whole DIPs gave 1079x1914 (411.05x729.14)."""
    doc = fixture("android_chrome")
    vals = {"inner_width": 411, "inner_height": 729, "viewport_units": {"svh": 729.52, "lvh": 865.52, "dvh": 729.52}}
    for o in doc["observations"]:
        if o["category"] == "display" and o["name"] in vals:
            o["value"] = vals[o["name"]]
    seen = {"width": 411.4285583496094, "height": 729.5238037109375, "scale": 1, "offset_top": 0}
    doc["observations"].append({"category": "display", "name": "media_features", "value": {"visual_viewport": seen},
                                "status": "available", "source": "visualViewport", "method": "api", "note": ""})  # fmt: skip
    r, _rows = plan(doc)
    assert r.env is not None and r.env.viewport_pixels is not None
    assert (r.env.viewport_pixels.width, r.env.viewport_pixels.height) == (1080, 1915)
    assert switches(r.env)["lds-viewport-px"] == "1080x1915" and switches(r.env)["lds-viewport"] == "411x729"
    assert "lds-viewport-px" not in switches(r.env, ALL - {"viewport_pixels"})  # a build without 0130
    ok = validate(r.env, Context(runtime="chromium", isolation="process", build_version="158.0.8127.107",
                                 build_patch={"features": sorted(ALL - {"viewport_pixels"})}))  # fmt: skip
    assert ok.params["viewport_pixels"] == UNSUPPORTED
    # a zoomed page's visual viewport is not the view: whole DIPs stay
    seen.update(scale=1.25)
    assert plan(doc)[0].env.viewport_pixels is None  # type: ignore[union-attr]
