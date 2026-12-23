"""Translate BrowserEnvironmentConfig into Chromium flags (the LDS build's --lds-* switches), Chromium prefs (the
permissions as content settings) and process env. No value goes over DevTools: CPU throttling is patch 0070's
--lds-cpu-throttling (the runtime host's file)."""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any
from xml.sax.saxutils import escape

from lds.network import tcpfp
from lds.platform import fontconfig as platform_fontconfig
from lds.runtime.browser import gpu
from lds.schemas.environment import (
    EXT_PARAM_LIMITS,
    PLS_REPORTED,
    SAMPLE_FORMATS,
    SIZE_LIMITS,
    BatteryStatus,
    BrowserEnvironmentConfig,
    Connection,
    DisplayColor,
    FontFace,
    MediaCap,
    ScreenArea,
    ScreenDetail,
    SensorSet,
    SpeechVoice,
    SystemFont,
    TouchInput,
    WebAuthnAnswers,
    WebGLCaps,
    WebGLRender,
)
from lds.services import chrome_ranges, exit_locale


def ua_metadata(env: BrowserEnvironmentConfig) -> dict[str, Any] | None:
    """The --lds-ua-metadata document; a brand list the profile leaves to the build is left out (patch 0001 then
    sends the build's own, feature ch_build_grease); an empty list stays empty (no brands)."""
    ch = env.client_hints
    if ch is None:
        return None
    lists = {"brands": ch.brands, "fullVersionList": ch.full_version_list}
    return {
        **{k: [b.model_dump() for b in v] for k, v in lists.items() if v is not None},
        "platform": ch.platform,
        "platformVersion": ch.platform_version,
        "architecture": ch.architecture,
        "bitness": ch.bitness,
        "model": ch.model,
        "mobile": ch.mobile,
        "wow64": ch.wow64,
    }


def build_brands(env: BrowserEnvironmentConfig) -> bool:
    """Client Hints that leave a brand list to the build (sent only by a build with the feature ch_build_grease)."""
    ch = env.client_hints
    return ch is not None and (ch.brands is None or ch.full_version_list is None)


def _touch(env: BrowserEnvironmentConfig) -> bool | None:
    return env.touch if env.touch is not None else (True if env.mobile else None)


# ---- a phone's screen, window, toolbar, keyboard and touches -------------------------------
# Chrome on Android's toolbar above the page (dp), shown at the page's top: lvh is svh plus it.
BROWSER_CONTROLS = 56
# An Android on-screen keyboard (Gboard with its suggestion strip) on a phone in portrait (dp): a class value, the
# capture page cannot open a keyboard by itself.
VIRTUAL_KEYBOARD = 300
STATUS_BAR = 24  # Android's status bar (dp) above the toolbar: where the page's view starts, with the toolbar
# A fingertip on a phone's touch screen: Touch.radiusX/Y in CSS px and Touch.force, plausible values of Chrome on
# Android (the capture page's tap gives the device's own).
TOUCH_RADIUS, TOUCH_FORCE = 12.0, 0.45


def android(env: BrowserEnvironmentConfig) -> bool:
    return chrome_ranges.target_os(env) == "android"


def browser_controls(env: BrowserEnvironmentConfig) -> int | None:
    """The phone toolbar's height a mobile profile shows (Android's by default), or None."""
    if not env.mobile:
        return None
    return env.browser_controls or (BROWSER_CONTROLS if android(env) else None)


def virtual_keyboard(env: BrowserEnvironmentConfig) -> int | None:
    if not env.mobile:
        return None
    return env.virtual_keyboard or (VIRTUAL_KEYBOARD if android(env) else None)


def touch_input(env: BrowserEnvironmentConfig) -> TouchInput | None:
    """A touch-screen phone's touches from the mouse (patch 0042): the profile's, or a fingertip at Chrome on
    Android's view origin (below the status bar and the toolbar)."""
    if not (env.mobile and _touch(env)):
        return None
    # the toolbar above the page: lvh - svh counts Chrome's bottom bars too (140 CSS px on a Pixel 9a)
    top = STATUS_BAR + min(browser_controls(env) or 0, BROWSER_CONTROLS)
    return env.touch_input or TouchInput(radius=TOUCH_RADIUS, force=TOUCH_FORCE, offset_x=0, offset_y=top)


WINDOWS_TASKBAR = (48, 40)  # Windows 11's taskbar at the screen's bottom (effective px), Windows 10's


def screen_avail(env: BrowserEnvironmentConfig) -> ScreenArea | None:
    """The screen's available area: the profile's; Chrome on Android's whole screen (Chromium 157 there gives the
    display's bounds as its work area); a Windows PC's above its taskbar (Windows 11 from Client Hints
    platformVersion 13, else 10); else None (this host's: the whole Xvfb screen, no menu bar or Dock)."""
    s = env.screen
    if env.screen_avail is not None or s is None:
        return env.screen_avail
    os_name = chrome_ranges.target_os(env)
    if os_name == "android" and env.mobile:
        return ScreenArea(x=0, y=0, width=s.width, height=s.height)
    if os_name != "windows":
        return None
    version = (env.client_hints.platform_version if env.client_hints else "").split(".")[0]
    taskbar = WINDOWS_TASKBAR[1] if version.isdigit() and int(version) < 13 else WINDOWS_TASKBAR[0]
    return ScreenArea(x=0, y=0, width=s.width, height=max(1, s.height - taskbar))


# Desktop Chrome's frame around the page (outerWidth - innerWidth, outerHeight - innerHeight), by the OS it presents:
# Chrome 157's tab strip and toolbar on a MacBook Air M4 (its page 121 px from the
# top below the 33 px menu bar, the window the available height; its 143 has more bars, a bookmarks bar),
# Chrome 149 on Linux, Chrome 158 on Windows (the 8 px resize borders, the tab strip,
# toolbar and bottom border, as real Chrome windows on Windows Server measure; maximized, a Windows 11 PC shows the
# same 87 px of tab strip and toolbar without the borders)
WINDOW_FRAME = {"macos": (0, 88), "linux": (0, 136), "windows": (16, 95)}


def desktop_window(env: BrowserEnvironmentConfig) -> ScreenArea | None:
    """A desktop profile's browser window (--window-size, --window-position: outerWidth/outerHeight, screenX/screenY):
    the profile's own, unless it is just the viewport outside fullscreen (no browser bars: a headless trait, LD8);
    then the viewport in its OS's frame (WINDOW_FRAME) at the available area's corner, no larger than that area (a
    window filling it, its bars what the viewport leaves) and never smaller than the viewport. None: a phone (its
    window is its screen), no viewport, or an OS without a measured frame (the viewport's size, stock)."""
    w, view, screen = env.window, env.viewport, env.screen
    if env.mobile:
        return None
    if w and (view is None or (w.width, w.height) != (view.width, view.height) or view == screen):
        return w
    frame = WINDOW_FRAME.get(chrome_ranges.target_os(env) or "")
    if view is None or frame is None:
        return w
    area = screen_avail(env) or (ScreenArea(x=0, y=0, width=screen.width, height=screen.height) if screen else None)
    width, height = view.width + frame[0], view.height + frame[1]
    if area is not None:
        # shortcut: Windows' maximized window (8 px past the work area, screenX -8) is not modelled: an X screen holds
        # no window left of or above 0,0; the area's own size instead
        width, height = max(view.width, min(width, area.width)), max(view.height, min(height, area.height))
    return ScreenArea(x=area.x if area else 0, y=area.y if area else 0, width=width, height=height)


def view_offset(env: BrowserEnvironmentConfig) -> tuple[int, int] | None:
    """Patch 0041 (view_offset): where the presented OS's Chrome has a tab's page in its desktop window
    (--lds-view-offset): the window's extra width split evenly to the sides (Windows' 8 px of invisible border), the
    rest of its extra height above (tab strip and toolbar; Windows' bottom border is its side's), so a mousemove's
    screenX - clientX is screenX + (outerWidth - innerWidth) / 2 as on Windows. None: no desktop window or viewport."""
    w, view = desktop_window(env), env.viewport
    if w is None or view is None:
        return None
    side = max(0, (w.width - view.width) // 2)
    return side, max(0, w.height - view.height - side)


@functools.cache
def keyboard_layouts() -> dict[str, Any]:
    """keyboard_layouts.json (scripts/keyboard_layouts.py): getLayoutMap() of Windows' and XKB's layouts, by locale."""
    return dict(json.loads(Path(__file__).with_name("keyboard_layouts.json").read_text(encoding="utf-8")))


def other_identity(env: BrowserEnvironmentConfig) -> bool:
    """A profile that presents another device than this host: a User-Agent, Client Hints, platform or mobile of its
    own. Such a profile takes its class's values where it has none, never this machine's (an RDP session's reduced
    motion and frame rate, this host's keyboard)."""
    return any((env.user_agent, env.client_hints, env.platform, env.mobile))


# navigator.keyboard.getLayoutMap() of a US keyboard in Chrome on macOS (a MacBook Air M4's Chrome 157):
# the 48 keys of Windows' US layout (keyboard_layouts.json, as LDS Chromium 158 listed it on Windows Server 2025) but
# the ISO key left of Z, IntlBackslash, which macOS's US layout gives as "§"
MAC_US_LAYOUT = {
    **{f"Key{c}": c.lower() for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}, **{f"Digit{d}": d for d in "0123456789"},
    "Backquote": "`", "Backslash": "\\", "BracketLeft": "[", "BracketRight": "]", "Comma": ",", "Equal": "=",
    "IntlBackslash": "§", "Minus": "-", "Period": ".", "Quote": "'", "Semicolon": ";", "Slash": "/",
}  # fmt: skip


def keyboard_layout(env: BrowserEnvironmentConfig, shift: bool = False) -> dict[str, str] | None:
    """navigator.keyboard.getLayoutMap(): the profile's; Android's empty map; on Windows, Linux and ChromeOS the
    layout a person of the profile's language has there (the exit's with follow_exit: AZERTY in France,
    Turkish Q in Turkey, JIS in Japan; US where that language's own layout is not Latin), from the OS's own tables; a
    US Mac keyboard for a macOS identity; else None (this host's: a Mac's own). shift: that layout's keys
    with Shift down instead (what the agent types with), None but from the OS's tables."""
    if env.keyboard_layout is not None:
        return None if shift else env.keyboard_layout
    if android(env):
        return None if shift else {}
    # no other OS presented: the build's own, this host's
    os_name = gpu.profile_os(env)
    if os_name == "macos":
        # shortcut: no macOS layout tables, so a Mac identity has a US Mac keyboard in every language; add Apple's
        # layouts to keyboard_layouts.json once captures of other languages exist
        return dict(MAC_US_LAYOUT) if other_identity(env) and not shift else None
    if os_name not in ("windows", "linux", "chromeos"):
        return None
    data = keyboard_layouts()
    tag = env.system_locale or (env.languages[0] if env.languages else "en-US")
    win, xkb = data["locales"].get(tag) or data["locales"].get(tag.split("-")[0]) or data["us"]
    table = ("windows" if os_name == "windows" else "xkb") + ("_shift" if shift else "")
    return dict(data[table][win if os_name == "windows" else xkb])


# ---- the device's sensors, battery, link, cameras, voices and WebAuthn (patches 0044-0048) -------
# A profile's class values where it has no captured one: static per profile (its noise seed), never this machine's
# and never drawn again at a launch.
PHONE_SENSORS: list[Any] = ["accelerometer", "gyroscope", "magnetometer"]
PHONE_TILT = 1.5  # degrees: a phone lying on a table is within this of flat
PHONE_DISCHARGE = 0.08  # of a full charge per hour: a phone with its screen on and a browser open
# Google Chrome's network voices (its Google Network Speech component, on Windows, macOS and Linux), in its order;
# two names have a no-break space after Google, as Chrome 158 on macOS listed them
GOOGLE_VOICES = [
    *(
        SpeechVoice(name=n, lang=lang, local=False)
        for n, lang in (
            ("Google Deutsch", "de-DE"), ("Google US English", "en-US"), ("Google UK English Female", "en-GB"),
            ("Google UK English Male", "en-GB"), ("Google español", "es-ES"),
            ("Google español de Estados Unidos", "es-US"), ("Google français", "fr-FR"), ("Google हिन्दी", "hi-IN"),
            ("Google Bahasa Indonesia", "id-ID"), ("Google italiano", "it-IT"), ("Google 日本語", "ja-JP"),
            ("Google 한국의", "ko-KR"), ("Google Nederlands", "nl-NL"), ("Google polski", "pl-PL"),
            ("Google português do Brasil", "pt-BR"), ("Google русский", "ru-RU"),
            ("Google\u00a0普通话（中国大陆）", "zh-CN"), ("Google\u00a0粤語（香港）", "zh-HK"),
            ("Google 國語（臺灣）", "zh-TW"),
        )
    ),
]  # fmt: skip


@functools.cache
def voice_classes() -> dict[str, Any]:
    """voice_classes.json: the Windows speech packs' voices and macOS's lists per system language (its "source"s)."""
    return dict(json.loads(Path(__file__).with_name("voice_classes.json").read_text(encoding="utf-8")))


# a language's speech pack where its region has none: Spanish outside Spain is Mexico's (Latin America's display
# language), Arabic outside Saudi Arabia the generic (Egyptian) one
WINDOWS_PACK = {"es": "es-MX", "fr": "fr-FR", "de": "de-DE", "en": "en-US", "pt": "pt-PT", "zh": "zh-CN", "nl": "nl-NL",
                "ar": "ar-EG", "no": "nb-NO"}  # fmt: skip


def windows_voices(language: str) -> list[SpeechVoice]:
    """Chrome on a Windows set up in `language`: its speech pack's voices (the tag's, else its language's), then
    Google's. A language without a pack (Ukrainian, Kazakh, Georgian, ...) gets an English Windows' (en-US)."""
    packs = voice_classes()["windows"]["packs"]
    lang = language.split("-")[0].lower()
    tag = next((t for t in packs if t.lower() == language.lower()), None)
    tag = tag or WINDOWS_PACK.get(lang) or next((t for t in packs if t.split("-")[0] == lang), "en-US")
    return [*(SpeechVoice(name=n, lang=tag) for n in packs[tag]), *GOOGLE_VOICES]


# a language's macOS localization where its region has none of its own (Norwegian is Bokmål's)
MAC_LOCALIZATION = {"zh": "zh-CN", "pt": "pt-BR", "no": "nb", "nn": "nb"}


def mac_voices(language: str, google: bool) -> list[SpeechVoice]:
    """Chrome on a Mac set up in `language`: the list of macOS in that system language (voice names in it, its
    voice first), then Google's network voices in Google Chrome. The tag's localization, Latin America's Spanish
    outside Spain, else its language's; a language macOS is not offered in (Bulgarian, Kazakh, ...) an English Mac's."""
    lists = voice_classes()["macos"]["lists"]
    lang, _, region = language.lower().partition("-")
    by_tag = {k.lower(): k for k in lists}
    latin = "es-419" if lang == "es" and region not in ("", "es") else ""
    key = by_tag.get(language.lower()) or latin or by_tag.get(MAC_LOCALIZATION.get(lang, lang).lower()) or "en"
    return [*(SpeechVoice(name=v["name"], lang=v["lang"]) for v in lists[key]), *(GOOGLE_VOICES if google else [])]


# Chrome on Windows 10/11 (en-US): the three Windows voices, then Google's
WINDOWS_VOICES = windows_voices("en-US")


def _unit(env: BrowserEnvironmentConfig, salt: str) -> float:
    """A number in [0, 1) of the profile (its noise seed and `salt`): the same at every launch."""
    import hashlib

    digest = hashlib.sha256(f"{env.noise_seed or ''}:{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def sensors(env: BrowserEnvironmentConfig) -> SensorSet:
    """The device's motion sensors: the profile's; a phone's three lying at rest almost flat; else none (a desktop)."""
    if env.sensors is not None:
        return env.sensors
    if not env.mobile:
        return SensorSet()
    tilt = [round(PHONE_TILT * (2 * _unit(env, s) - 1), 2) for s in ("beta", "gamma")]
    return SensorSet(types=PHONE_SENSORS, beta=tilt[0], gamma=tilt[1], alpha=round(360 * _unit(env, "alpha"), 2) % 360)


def sensors_switch(env: BrowserEnvironmentConfig) -> str:
    """--lds-sensors: none, or TYPES,BETA,GAMMA,ALPHA,SEED (the seed: the profile's static sensor traits)."""
    s = sensors(env)
    if not s.types:
        return "none"
    types = "".join(t[0] for t in s.types)  # a, g, m
    return f"{types},{s.beta:g},{s.gamma:g},{s.alpha:g},{int(_unit(env, 'sensors') * 2**64):016x}"


def battery_status(env: BrowserEnvironmentConfig) -> BatteryStatus | None:
    """The device's battery: None when the privacy setting fixes it (patch 0009); the profile's; a phone on discharge
    (Chrome on Android without the battery's current: no time estimates); else on mains, full (what Chromium reports
    for a desktop without a battery)."""
    if env.battery == "fixed":
        return None
    if env.battery_status is not None:
        return env.battery_status
    if env.mobile:
        level = round(0.35 + 0.6 * _unit(env, "battery"), 2)
        return BatteryStatus(level=level, charging=False, rate=PHONE_DISCHARGE, times=not android(env))
    return BatteryStatus(level=1, charging=True, rate=0, times=False)


def connection(env: BrowserEnvironmentConfig) -> Connection | None:
    """navigator.connection's link: the profile's; Chrome on Android on Wi-Fi; else none to set (desktop Chrome does
    not expose type and downlinkMax)."""
    return env.connection or (Connection(type="wifi") if android(env) else None)


def front_facing(facing: Mapping[str, str]) -> str:
    """The way a device's front camera looks: "user" when one of its cameras does, else its first camera's."""
    return "user" if "user" in facing.values() else next(iter(facing.values()))


def camera_facing(env: BrowserEnvironmentConfig, camera: str | None) -> dict[str, str] | None:
    """Which way the profile's camera (`camera`: its V4L2 name, which patch 0046 matches) looks: as the profile's map
    names it; else as the device's front camera (a captured map has the device's own camera names); a phone's one
    camera is its front camera; {} none."""
    if not camera or env.camera_facing == {}:
        return None
    if env.camera_facing:
        return {camera: env.camera_facing.get(camera) or front_facing(env.camera_facing)}
    return {camera: "user"} if env.mobile else None


def speech_voices(env: BrowserEnvironmentConfig) -> list[SpeechVoice] | None:
    """speechSynthesis.getVoices(): the profile's (captured); else its class's in the profile's language (the exit's
    with follow_exit; the system voice follows it): Chrome on a Windows set up in it
    (windows_voices), on a Mac set up in it (mac_voices), Google Chrome on Linux (Google's network voices: Linux
    Chrome has no local voice without --enable-speech-dispatcher); else None (this build's: none, as Chrome on
    Android lists in its captures; ChromeOS lists the device's own voices, which only a capture gives)."""
    if env.speech_voices is not None:
        return env.speech_voices
    os_name = chrome_ranges.target_os(env)
    language = env.system_locale or (env.languages[0] if env.languages else "en-US")  # the system's, not Chrome's
    if os_name == "windows":
        return windows_voices(language)
    brands = env.client_hints.brands if env.client_hints else None
    # Chromium itself has no network voices; Google Chrome by its brand (a snapshot's) or by an explicit brand list
    google = google_chrome(env) or any(b.brand == "Google Chrome" for b in brands or [])
    if os_name == "macos":
        return mac_voices(language, google)
    return GOOGLE_VOICES if os_name == "linux" and google else None


def webauthn(env: BrowserEnvironmentConfig) -> WebAuthnAnswers:
    """WebAuthn's answers: the profile's (captured); else the class's: a phone, Mac or Windows PC has a platform
    authenticator (screen lock, Touch ID, Windows Hello) and a Bluetooth LE radio; Chrome on Linux has neither."""
    if env.webauthn is not None:
        return env.webauthn
    presented = chrome_ranges.target_os(env) or "linux"
    platform = presented in ("android", "macos", "windows", "chromeos")
    return WebAuthnAnswers(uvpaa=platform, conditional=True, hybrid=platform)


# ---- the device's media support, display and platform UI (patch 0049) -------------------------
# A profile's class values where it has no captured one, by the OS it presents; never this machine's.
DISPLAY_CLASS = {
    "android": DisplayColor(gamut="srgb", hdr=True),  # Chrome on a Pixel 9a (captured); many phones show HDR
    "macos": DisplayColor(gamut="p3", hdr=True),  # every Apple silicon Mac's built-in display
    "windows": DisplayColor(gamut="srgb", hdr=False),
    "chromeos": DisplayColor(gamut="srgb", hdr=False),
}
# Blink's editing behaviour per platform (third_party/blink/renderer/core/frame/settings.json5 editingBehaviorType)
# (Linux's too: a Windows or macOS build's own is its OS's)
EDITING = {"android": "android", "macos": "mac", "windows": "win", "chromeos": "chromeos", "linux": "unix"}
EDITING_TYPE = {"mac": 0, "win": 1, "unix": 2, "android": 3, "chromeos": 4}
# BarcodeDetector.getSupportedFormats(): Google Play services' detector (Chrome on Android) and the Vision framework's
# (Chrome on a Mac), in the order Chromium lists them
ANDROID_BARCODES: list[Any] = ["aztec", "code_128", "code_39", "code_93", "codabar", "data_matrix", "ean_13", "ean_8",
                               "itf", "pdf417", "qr_code", "upc_a", "upc_e"]  # fmt: skip
MAC_BARCODES: list[Any] = ["aztec", "code_128", "code_39", "code_93", "codabar", "data_matrix", "ean_13", "ean_8",
                           "itf", "pdf417", "qr_code", "upc_e"]  # fmt: skip
# The decoders every phone, Mac and Windows PC of the class has in hardware (H.264 and VP9; VP8 on Android SoCs)
HW = MediaCap(smooth=True, power_efficient=True, hardware=True)
MEDIA_CLASS = {
    "android": {"h264": HW, "hevc": HW, "vp8": HW, "vp9": HW},
    "macos": {"h264": HW, "hevc": HW, "vp9": HW},
    "windows": {"h264": HW, "hevc": HW, "vp9": HW},
    "chromeos": {"h264": HW, "hevc": HW, "vp9": HW},
}
# GPUs with an AV1 hardware decoder, by the renderer pages read: Apple M3 and later (a MacBook Air M4 answers
# AV1 hardware and powerEfficient), Intel Xe (Tiger Lake on) and Arc, NVIDIA RTX 30 and later, AMD RX 6000 and later.
# Intel's Gen 12 and later as Windows names them, "UHD Graphics (0x00009A60)": the device id (Tiger Lake 9Axx, Rocket
# Lake 4Cxx, Alder Lake 46xx, Raptor Lake A7xx, DG1 4905, Meteor Lake 7Dxx, Lunar Lake 64xx; a Windows 11
# PC's UHD Graphics 0x9A60 answers AV1 hardware and powerEfficient) or Mesa's code name
AV1_GPU = re.compile(
    r"Apple M([3-9]|\d\d)\b|Intel.*\b(Xe|Arc)\b|RTX [3-9]0[5-9]0|RTX A\d{3,4}|RX [6-9]\d{3}"
    r"|Intel.*\(0x0000(9A|4C|46|A7|7D|64)[0-9A-F]{2}\)|Intel.*\(0x00004905\)|\((TGL|RKL|ADL|RPL|DG1|MTL|LNL)\b"
)
# A device class's built-in camera, microphone and speakers (environment.class_devices) as Chrome lists them there,
# with their groupId classes: a Windows laptop's from a real Chrome on Windows list (Realtek's microphone and speakers
# share one group, the camera its own; the camera faces the user), a MacBook Pro's in macOS's own strings with Chrome's
# suffixes (apple_names writes them in the profile's language; each its own group until a capture says otherwise).
CLASS_DEVICES: dict[str, dict[str, Any]] = {
    "windows": {"camera": "Integrated Camera (5986:2137)", "facing": "user",
                "microphone": "Microphone Array (Realtek(R) Audio)", "speakers": "Speakers (Realtek(R) Audio)",
                "groups": {"Microphone Array (Realtek(R) Audio)": 0, "Speakers (Realtek(R) Audio)": 0}},
    "macos": {"camera": "MacBook Pro Camera (0000:0001)", "facing": None,
              "microphone": "MacBook Pro Microphone (Built-in)", "speakers": "MacBook Pro Speakers (Built-in)",
              "groups": {}},
}  # fmt: skip
WINDOWS_WHEEL = 100  # Chrome on Windows: a notch scrolls 100 px (3 lines); this host's X server gives 120


# Chrome 158 on Windows 11 with Windows' default palette, where it differs from Chromium's own colors: its light
# scheme takes the OS colors (ui/color/win/css_system_color_mixer_win.cc; HotTrackingColor 0 102 204, Hilight
# 0 120 212, ButtonFace 240 240 240, GrayText 109 109 109), its dark one Chromium's selection. Measured with
# getComputedStyle on Windows Server 2025 (Windows 11 24H2's defaults). The selection's text and
# selected item are Chromium's own too, but a Mac build's are AppKit's (black on b3d7ff): listed for a Mac host.
WINDOWS_SYSTEM_COLORS = {
    "light": {"activetext": "0066ccff", "linktext": "0066ccff", "visitedtext": "0066ccff", "highlight": "0078d4ff",
              "highlighttext": "ffffffff", "selecteditem": "1967d2ff", "selecteditemtext": "ffffffff",
              "graytext": "6d6d6dff", "buttonface": "f0f0f0ff", "buttonhighlight": "f0f0f0ff",
              "buttonshadow": "f0f0f0ff", "threedface": "f0f0f0ff"},
    "dark": {"highlight": "1967d2ff", "highlighttext": "ffffffff"},
}  # fmt: skip
# Chrome on macOS with the default (blue) accent, where it differs from Chromium's own colors: the selection is
# AppKit's selected text background. Measured on a MacBook Air M4 (Chrome 157 and Brave 158
# captures).
MAC_SYSTEM_COLORS = {
    "light": {"highlight": "80bcfe99", "highlighttext": "000000ff", "selecteditem": "b3d7ffff",
              "selecteditemtext": "000000ff"},
    "dark": {"highlight": "b3d7ffcc", "highlighttext": "000000ff"},
}  # fmt: skip
PLATFORM_SYSTEM_COLORS = {"windows": WINDOWS_SYSTEM_COLORS, "macos": MAC_SYSTEM_COLORS}


def system_colors(env: BrowserEnvironmentConfig) -> dict[str, dict[str, str]] | None:
    """--lds-system-colors' value: the device's captured colors over its platform's defaults (Windows': Chrome takes
    the OS palette there, which a build never takes from this machine; macOS's selection); None for a build's own."""
    own = PLATFORM_SYSTEM_COLORS.get(chrome_ranges.target_os(env) or "", {})
    captured = env.system_colors or {}
    merged = {s: {**own.get(s, {}), **captured.get(s, {})} for s in ("light", "dark")}
    return {s: v for s, v in merged.items() if v} or None


def display_color(env: BrowserEnvironmentConfig) -> DisplayColor | None:
    """The device's display gamut and HDR: the profile's, its class's, else None (this host's)."""
    return env.display_color or DISPLAY_CLASS.get(chrome_ranges.target_os(env) or "")


def scrollbars(env: BrowserEnvironmentConfig) -> str | None:
    """overlay: the page's scrollbars take no room (a Mac's default with a trackpad); None: classic, Chromium's Fluent
    scrollbars of Linux and Windows alike (15 px) and a Mac's legacy ones, or a phone's (patch 0012 has them)."""
    if env.mobile:
        return None
    s = env.scrollbars or ("overlay" if chrome_ranges.target_os(env) == "macos" else None)
    return s if s == "overlay" else None


def wheel_delta(env: BrowserEnvironmentConfig) -> int | str | None:
    """Pixels one wheel notch scrolls: the profile's, Windows's 100, a Mac's "mac" (macOS's accelerated tenth of a
    line, patch 0052), else None (this host's 120, as Linux)."""
    by_os: dict[str, int | str] = {"windows": WINDOWS_WHEEL, "macos": "mac"}
    return env.wheel_delta or by_os.get(chrome_ranges.target_os(env) or "")


def editing(env: BrowserEnvironmentConfig) -> str | None:
    """Blink's editing behaviour of the presented platform (None: an OS LDS does not know, the build's own)."""
    return env.editing or EDITING.get(chrome_ranges.target_os(env) or "")


def barcode_formats(env: BrowserEnvironmentConfig) -> list[str] | None:
    """BarcodeDetector's formats: the profile's, Android's or a Mac's, else None (no BarcodeDetector there)."""
    if env.barcode_formats is not None:
        return list(env.barcode_formats)
    return {"android": ANDROID_BARCODES, "macos": MAC_BARCODES}.get(chrome_ranges.target_os(env) or "")


def xr_modes(env: BrowserEnvironmentConfig) -> list[str] | None:
    """The immersive WebXR modes: the profile's; an Android phone's AR (ARCore); a Mac's, Windows PC's or Chromebook's
    none (no headset); None for Linux, this build's own (no XR runtime either)."""
    if env.xr_modes is not None:
        return list(env.xr_modes)
    os_name = chrome_ranges.target_os(env)
    return ["immersive-ar"] if os_name == "android" else [] if os_name in ("macos", "windows", "chromeos") else None


def memory_for_heap(heap: float, android: bool) -> int:
    """Invert the old generation and three semi-spaces in a captured heap limit."""
    mib = heap / 2**20
    if android:
        # Below 8 GiB V8 rounds memory / 512 up to a power of two in [2, 8] MiB.
        # At 8 GiB the three semi-spaces grow from 24 to 96 MiB in total.
        semi = 2 if mib <= 262 else 4 if mib <= 524 else 8 if mib < 2144 else 32
        return max(256, round((mib - 3 * semi) * 4))
    old = mib - 96 if mib >= 1024 + 96 else mib - 6 if mib <= 64 + 6 else mib * 32 / 35
    return max(256, round(old * 2))


def physical_memory(env: BrowserEnvironmentConfig) -> int | None:
    """The device's memory in MiB for V8's heap: the profile's, else navigator.deviceMemory's (a lower bound: Chrome
    reports at most 8 GiB), else None (this host's)."""
    return env.physical_memory or (int(env.device_memory * 1024) if env.device_memory else None)


def icu_data(env: BrowserEnvironmentConfig) -> str | None:
    """Patch 0049's data set for the profile. None selects this build's default."""
    i = env.icu_data or ("android" if android(env) else None)
    return i if i in ("android", "edge") else None


def media_caps(env: BrowserEnvironmentConfig) -> dict[str, MediaCap] | None:
    """MediaCapabilities and WebCodecs hardware answers: the profile's (captured), its class's (with AV1 where its GPU
    identity decodes it, AV1_GPU), else None."""
    if env.media_caps:
        return env.media_caps
    cls = MEDIA_CLASS.get(chrome_ranges.target_os(env) or "")
    ident = env.webgl_identity
    renderer = (ident.unmasked_renderer or ident.renderer or "") if ident else ""
    return {**cls, "av1": HW} if cls and AV1_GPU.search(renderer) else cls


def class_devices(env: BrowserEnvironmentConfig) -> dict[str, Any] | None:
    """The device class's camera, microphone and speakers a profile without its own lists (environment.class_devices),
    by its presented OS; None: none of them (never this machine's)."""
    return CLASS_DEVICES.get(chrome_ranges.target_os(env) or "") if env.class_devices else None


def hevc_software(env: BrowserEnvironmentConfig) -> bool:
    """patch 0058: HEVC decoded by this build's FFmpeg for a device whose Chrome decodes HEVC (its
    platform decoder on a Mac, an Android phone, a Windows PC, a Chromebook; or captured in media_caps), unless the
    device lacks it (codecs_deny). A Linux identity keeps this build's own HEVC (a hardware decoder, or none)."""
    if "hevc" in (env.codecs_deny or ()):
        return False
    return "hevc" in (env.media_caps or {}) or (chrome_ranges.target_os(env) or "") in MEDIA_CLASS


def platform_media_flags(env: BrowserEnvironmentConfig, features: frozenset[str]) -> list[str]:
    """patch 0049: the device's codecs, media answers, display, system colors, wheel, barcode
    formats, WebXR modes, heap memory, ICU data and frame rate. Editing behaviour and overlay scrollbars are stock
    switches (chromium_flags)."""
    import base64
    import json

    def b64(doc: Any) -> str:
        return base64.b64encode(json.dumps(doc, ensure_ascii=False).encode()).decode()

    flags = []
    if env.codecs_deny and "codecs_deny" in features:
        flags.append(f"--lds-codecs-deny={','.join(env.codecs_deny)}")
    if "xhe_aac" in features and xhe_aac(env):
        flags.append("--lds-xhe-aac")
    if "ai_models" in features and ai_models(env):
        flags.append("--lds-ai-models")
    if env.media_containers and "media_containers" in features:
        flags.append(f"--lds-media-containers={','.join(env.media_containers)}")
    if hevc_software(env) and "hevc_software" in features:
        flags.append("--lds-hevc-decoder=software")
    if env.media_grid and "media_grid" in features:
        flags.append(f"--lds-media-grid={b64(env.media_grid)}")
        if "hardware_video" in features and (hardware := hardware_video(env)):
            flags.append(f"--lds-hardware-video={hardware}")
    # An Android Chrome does not copy the pictures of its own decoders for the compositor.
    if "hardware_video" in features and api_platform(env) == "android":
        flags.append("--disable-gpu-memory-buffer-video-frames")
    if env.webrtc_codecs is not None and "webrtc_codecs" in features:  # patch 0087
        flags.append(f"--lds-webrtc-codecs={b64({k: [list(c) for c in env.webrtc_codecs.get(k, [])]
                                                 for k in ('send', 'receive')})}")  # fmt: skip
    if (caps := media_caps(env)) and "media_caps" in features:
        flags.append(f"--lds-media-caps={b64({k: [c.smooth, c.power_efficient, c.hardware] for k, c in caps.items()})}")
    if (d := display_color(env)) and "display_color" in features:
        flags.append(f"--lds-display-color={d.gamut},{int(d.hdr)}")
    if (colors := system_colors(env)) and "system_colors" in features:
        flags.append(f"--lds-system-colors={b64(colors)}")
    if (w := wheel_delta(env)) and ("wheel_mac" if w == "mac" else "wheel") in features:
        flags.append(f"--lds-wheel={w}")
    if (b := barcode_formats(env)) is not None and ("barcode_formats" if b else "barcode_none") in features:
        flags.append(f"--lds-barcode-formats={','.join(b) or 'none'}")
    if env.chrome_app and api_platform(env) == "android" and "chrome_app" in features:
        flags.append("--lds-chrome-app")
    if env.policy_denied and "policy_denied" in features:
        flags.append(f"--lds-policy-denied={','.join(env.policy_denied)}")
    if (x := xr_modes(env)) is not None and "webxr" in features:
        flags.append(f"--lds-xr={','.join(x) or 'none'}")
    if (m := physical_memory(env)) and "physical_memory" in features:
        flags.append(f"--lds-physical-memory={m}")
    if (data := icu_data(env)) and f"icu_{data}" in features:
        flags.append(f"--lds-icu-data={data}")
    if (fps := frame_rate(env)) and "frame_rate" in features:  # exactly (patch 0016's --lds-max-fps lowers only)
        flags.append(f"--lds-frame-rate={min(fps, 240)}")
    return flags


CLASS_FRAME_RATE = 60  # Hz: a desktop display's and a phone's usual rate, Chrome's requestAnimationFrame at it


def frame_rate(env: BrowserEnvironmentConfig) -> int | None:
    """The page's frame rate (patch 0049, --lds-frame-rate): the profile's, else 60 Hz for another device's identity
    (an RDP session draws at about 32); None: this host's display."""
    return env.max_fps or (CLASS_FRAME_RATE if other_identity(env) else None)


def reduced_motion(env: BrowserEnvironmentConfig) -> str | None:
    """prefers-reduced-motion: the profile's, else no-preference for another device's identity (Windows' RDP session
    turns animations off, which Chrome there reports as reduce); None: this host's."""
    return env.reduced_motion or ("no-preference" if other_identity(env) else None)


# blink::mojom::PointerType / HoverType bits (the Blink settings DevTools touch emulation sets)
POINTER_BITS = {"none": 1, "coarse": 2, "fine": 4}


def pointer_settings(env: BrowserEnvironmentConfig) -> str | None:
    """The --blink-settings of the profile's inputs: primary pointer and hover, and every input's; None:
    this host's (its mouse: a fine pointer that hovers). A touch screen alone is coarse and cannot hover; a touch laptop
    has its touchpad's fine pointer first and the touch screen's coarse one besides."""
    touch = bool(_touch(env))
    if not touch and (env.pointer, env.hover, env.any_pointer, env.any_hover) == (None, None, None, None):
        return None
    primary = env.pointer or ("coarse" if touch and env.mobile else "fine")
    hover = env.hover if env.hover is not None else primary == "fine"
    every: list[str] = list(env.any_pointer) if env.any_pointer is not None else []
    if env.any_pointer is None:
        every = [*([primary] if primary != "none" else []), *(["coarse"] if touch and primary != "coarse" else [])]
    any_hover = env.any_hover if env.any_hover is not None else hover
    pointers = sum({POINTER_BITS[p] for p in every}) or POINTER_BITS["none"]
    hovers = (2 if any_hover else 0) | (1 if not hover or "coarse" in every else 0)
    return (
        f"primaryPointerType={POINTER_BITS[primary]},availablePointerTypes={pointers},"
        f"primaryHoverType={2 if hover else 1},availableHoverTypes={hovers or 1}"
    )


# Build features (native/chromium, lds-build.json "features") the backend uses: a parameter or protection reaches the
# browser only when the build lists its feature. Every feature a build lists is here or in BUILD_ONLY_FEATURES.
# Optional settings that a launch passes to native_flags alongside NATIVE_FEATURES only on a
# supporting build, including the extended desktop ICU archive installed by the Linux recipe.
GATED_FEATURES = frozenset(
    {"font_render_system", "noise_surfaces", "font_suffix_exclusions", "icu_edge", "ice_ports", "href_translate"}
)
NATIVE_FEATURES = frozenset(
    {
        "user_agent",
        "client_hints",
        "ch_build_grease",  # patch 0001: a brand list left out is the build's own, with its GREASE entry
        "ch_brand",  # patch 0060: with client_hints.brand those lists are that browser's (Google Chrome's)
        "ch_full_version",  # patch 0060: client_hints.full_version, the full version of the build's lists too
        "timezone_live",  # patch 0091: the zone follows the runtime's file (--lds-timezone-file), a new exit's
        # patch 0094: the languages follow the runtime's file (--lds-languages-file), a new exit's (the Intl locale,
        # as in Chrome, at the next start)
        "languages_live",
        "platform",
        "hardware_concurrency",
        "device_memory",
        "color_depth",
        "color_media",  # patch 0002: CSS (color) follows --lds-color-depth too (without it the validator warns)
        "timezone",
        "vendor",
        "locale",
        "keep_visible",
        "cpu_throttling",  # patch 0070: --lds-cpu-throttling, the runtime host's rate file (main thread, workers, live)
        "webgl_caps",
        "webgl_caps_angle",  # patch 0020: --lds-webgl-caps limits, precision and sample counts in ANGLE
        "webgl_caps_ext_params",  # patch 0020: point size, line width, anisotropy, clip/cull distances... lowered
        # patch 0020: --lds-webgl-caps' pixel local storage planes, reported only (webgl_caps_doc keeps the value only
        # with it, so it belongs to the launch's feature set, not BUILD_ONLY_FEATURES)
        "webgl_caps_pls_reported",
        "webgl_max_contexts",  # patch 0021: --lds-webgl-max-contexts
        "media_hw",  # patch 0022: --lds-media-hw
        "packed_targets",  # patch 0164, --lds-swiftshader packed format fallbacks
        "swiftshader_subgroups",  # patch 0182, --lds-swiftshader=sg<min>-<max>
        "shader_arithmetic",  # patch 0185, --lds-swiftshader arithmetic class
        "swiftshader_ubo",  # patch 0148: --lds-swiftshader=ubo16,ubo32,ubo64 or ubo128
        "swiftshader_limits",  # patch 0023: --lds-swiftshader=limits, SwiftShader's limits up to the device's
        "swiftshader_fp16",  # patch 0024: --lds-swiftshader=fp16, mediump/lowp in binary16 on SwiftShader
        "angle_precision_highp",  # patch 0024: with the stock enablePrecisionQualifiers off, mediump reported highp
        "swiftshader_ext",  # patch 0025: --lds-swiftshader=ext, the device's extensions SwiftShader lacks
        # WebGPU's features of the same ext mode: a profile with one of them needs the mode (gained_webgpu_features)
        "swiftshader_shader_f16",  # patch 0054: shader-f16
        "swiftshader_primitive_index",  # patch 0055: primitive-index
        "swiftshader_atomic_vec2u",  # patch 0184: atomic-vec2u-min-max
        "angle_shader_output",  # patch 0026: --lds-angle-shader-output, translated shaders in the device's language
        "swiftshader_render",  # patch 0027: --lds-swiftshader-render, filtering weights and math as a GPU's
        "swiftshader_math_modes",  # patch 0027: its math_precise (Apple's GPUs) and tan_rcp12 (a Mali's tan)
        "swiftshader_threads",  # patch 0072: --lds-swiftshader-threads, SwiftShader's workers as the device's cores
        "variations_client",  # patch 0073: --lds-variations-client, the device's state for Google's variations studies
        "webgpu_software",  # patch 0028: --lds-webgpu-software, SwiftShader's WebGPU adapter at the safe level
        "webgpu_caps",  # patch 0028: --lds-webgpu-caps, the device's features, limits, canvas format, no fallback
        "webgpu_canvas_gl",  # patch 0028: a WebGPU canvas on a GL texture, so the launch enables no Vulkan
        "aac_encoder",  # patch 0097: FFmpeg's AAC for an identity whose Chrome has one (stock PlatformAudioEncoder)
        "webgl_identity",
        "webgl_identity_debug_shaders",
        "webgl_identity_caveat",
        "gpu_power_preference",  # patch 0126: --lds-webgl-identity "power", a second GPU per powerPreference
        "profile_noise",  # not "farbling": that build keys noise per site and must never get a profile seed
        "profile_noise_readback",  # patch 0059: --lds-farbling-readback, getImageData gets the exports' noise too
        "noise_surfaces",  # patch 0079: --lds-noise-surfaces, the noise on the listed surfaces only
        "battery_fixed",
        "webrtc_off",
        "strip_tracking_params",
        "webgpu_adapter_masked",
        "screen",
        "viewport",
        "viewport_pixels",  # patch 0130: --lds-viewport-px, a phone's view in its screen's pixels (fractional CSS px)
        "color_scheme",
        "forced_colors",
        "geolocation",
        "keep_focused",
        "ipv4_only",
        "max_fps",
        "udp_relay",  # patch 0003: --lds-udp-relay, the runtime's relay for a gateway profile's UDP
        "quic_udp_relay",  # patch 0018: --lds-quic-relay, QUIC/HTTP-3 through that relay
        "proxy_locked",  # patch 0015: --lds-proxy-locked for gateway profiles
        "switches_file",  # patch 0014: the identifying switches through a 0600 file (FILE_SWITCHES)
        "switches_file_long",  # patch 0053's rows: the long device switches through that file too (LONG_FILE_SWITCHES)
        "widevine",  # args.gn: the build has the Widevine CDM (environment.enable_widevine)
        "widevine_switch",  # patch 0030: --lds-widevine, the CDM's component and hint file only with it
        "raster_arch",  # patch 0031: --lds-raster-arch, the device class's CPU raster code paths
        "raster_vendor",  # patch 0071: --lds-raster-vendor, a CPU vendor's x86 reciprocal estimates
        "raster_ml4_model",  # patch 0074: --lds-raster-arch=x64-ml4 also without AVX-512 (raster_cpu)
        "libm_bionic",  # patch 0032: --lds-libm=bionic, Android's sin, cos and sincos
        "font_platform",  # patch 0033: --lds-font-platform, the device OS's text parameters and metric rules
        "system_fonts",  # patch 0033: --lds-system-fonts, font: menu, status-bar, small-caption as on Windows
        "audio_arch",  # patch 0034: --lds-audio-arch, the device class's WebAudio code paths and FFT planner
        "libm_bionic_math",  # patch 0035: --lds-libm=bionic also gives bionic's exp, log, pow, hypot, atan2 and more
        "default_nan",  # patch 0036: --lds-arm-default-nan, V8 stores ARM's default NaN in float typed arrays
        "api_platform",  # patch 0040: --lds-api-platform, another platform's answers where Linux has none
        "screen_avail",  # patch 0041: --lds-screen-avail
        "view_offset",  # patch 0041: --lds-view-offset, the page's place in the presented OS's window frame
        "screen_label",  # patch 0041: --lds-screen-label, --lds-screen-internal
        "screens",  # patch 0041: --lds-screens, the device's several screens (getScreenDetails, isExtended)
        "screen_rotation",  # patch 0041: --lds-screen-rotation, and Emulation.updateScreen's rotation turns it
        "browser_controls",  # patch 0041: --lds-browser-controls (a phone's toolbar)
        "virtual_keyboard",  # patch 0041: --lds-virtual-keyboard (a phone's on-screen keyboard)
        "orientation_lock",  # patch 0041: --lds-orientation-lock (Android's screen.orientation.lock())
        "touch_input",  # patch 0042: --lds-touch-input (a phone's touches from the mouse)
        "keyboard_layout",  # patch 0043: --lds-keyboard-layout
        "soft_keyboard",  # patch 0043: --lds-soft-keyboard (keyCode 229 and composition)
        "sensors",  # patch 0044: --lds-sensors (a phone's motion sensors at rest, or none)
        "battery_status",  # patch 0045: --lds-battery (the device's battery)
        "connection",  # patch 0045: --lds-connection (navigator.connection type and downlinkMax)
        "camera_facing",  # patch 0046: --lds-camera-facing (front or back camera)
        "speech_voices",  # patch 0047: --lds-speech-voices
        "speech_recognition",  # patch 0047: --lds-speech-recognition=no-speech
        "webauthn_answers",  # patch 0048: --lds-webauthn
        # patch 0049
        "codecs_deny",  # --lds-codecs-deny: the codecs the device lacks
        "ai_models",  # patch 0191, --lds-ai-models: the built-in model waits to be downloaded, as on a capable device
        "xhe_aac",  # patch 0190, --lds-xhe-aac: xHE-AAC on FFmpeg where the presented system has a decoder
        "media_containers",  # patch 0134: --lds-media-containers, extra MimeUtil containers (audio/3gpp)
        "media_caps",  # --lds-media-caps: MediaCapabilities and WebCodecs hardware answers
        "media_grid",  # patch 0140: --lds-media-grid, measured video profiles by size and frame rate
        "hardware_video",  # patch 0194: --lds-hardware-video, the streams of the device's hardware encoder
        "webrtc_codecs",  # patch 0087: --lds-webrtc-codecs, WebRTC's video codecs lowered to the device's
        "hevc_software",  # patch 0058: --lds-hevc-decoder=software (FFmpeg's HEVC decoder in the build)
        "display_color",  # --lds-display-color: color-gamut, dynamic-range
        "system_colors",  # --lds-system-colors: CSS system colors
        "wheel",  # --lds-wheel: pixels per wheel notch
        "barcode_formats",  # --lds-barcode-formats: BarcodeDetector.getSupportedFormats()
        "barcode_none",  # patch 0193, --lds-barcode-formats=none: a detector that supports no format
        "chrome_app",  # patch 0193, --lds-chrome-app: an Android browser with chrome.app
        "policy_denied",  # patch 0199, --lds-policy-denied: what the device's browser itself allows no page
        "webxr",  # --lds-xr: navigator.xr.isSessionSupported() for immersive modes
        "physical_memory",  # --lds-physical-memory: V8's heap from the device's memory
        "icu_android",  # --lds-icu-data=android: Chrome on Android's ICU data
        "frame_rate",  # --lds-frame-rate: the device's frame rate exactly
        "video_devices",  # patch 0050: --lds-video-devices, only the profile's own cameras (manager)
        "wheel_mac",  # patch 0052: --lds-wheel=mac, a Mac's accelerated notch
        "font_fallback",  # patch 0053: --lds-font-fallback, Chrome on Android's fallback over fonts.xml (manager)
        "audio_arch_apple",  # patch 0056: --lds-audio-arch=arm64-apple, arm64's paths with the Mac's Biquad
        "libm_cr",  # patch 0056: --lds-libm=cr, CORE-MATH's log10f, log2f, powf and exp2f for Apple's libm
        "automation_stealth",  # patch 0063: --lds-automation-stealth, automation.stealth (manager)
    }
)
# The instructions each raster arch's code runs (Skia's SkX64::ML3 and ML4, /proc/cpuinfo names): this host must have
# them; the arm64 model is x86-64-v3 code (its fast paths are AVX2 and FMA). bionic's libm needs FMA: only glibc's FMA
# variants of sinf, cosf and sincosf return bionic's values (patch 0032).
# an arm64 host (an Apple Silicon Mac): ARM's own default NaN and code paths, no x86 ones
ARM_HOST = platform.machine().lower() in ("arm64", "aarch64")
_ML3: tuple[str, ...] = ("avx2", "fma", "bmi1", "bmi2", "f16c")
RASTER_CPU: dict[str, tuple[str, ...]] = {
    "arm64": _ML3,
    "x64-ml3": _ML3,
    "x64-ml4": ("avx512f", "avx512dq", "avx512cd", "avx512bw", "avx512vl"),
}
LIBM_CPU: dict[str, tuple[str, ...]] = {"bionic": ("fma",), "cr": ()}


def raster_cpu(features: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """RASTER_CPU for a build: with patch 0074's model of AVX-512 (raster_ml4_model) x64-ml4 runs on an x86-64-v3 CPU
    too, drawing what the instructions draw."""
    return {**RASTER_CPU, "x64-ml4": _ML3} if "raster_ml4_model" in features else RASTER_CPU


LIBM_FEATURE = {"bionic": "libm_bionic", "cr": "libm_cr"}  # the build feature each --lds-libm value needs
# WebAudio's code paths (patch 0034): arm64's run on any x86-64 CPU (a model of the AArch64 instructions); x64-avx
# takes vector_math's AVX kernels and RustFFT's AVX planner (it needs AVX and FMA), x64-sse41 RustFFT's SSE4.1 one;
# arm64-apple (patch 0056) is arm64's with the Mac's Biquad.
AUDIO_CPU: dict[str, tuple[str, ...]] = {
    "arm64": (), "arm64-apple": (), "x64-avx": ("avx", "fma"), "x64-sse41": ("sse4_1",)
}  # fmt: skip
AUDIO_FEATURE = {"arm64-apple": "audio_arch_apple"}  # else audio_arch


def raster_arch(env: BrowserEnvironmentConfig) -> str:
    """The CPU raster code paths of the identity's device class: arm64 for Android, iOS, an "arm" architecture and
    macOS without "x86" (Apple Silicon), else x86-64-v3 (AVX2 and FMA, without AVX-512: most Windows, Linux and Intel
    Mac computers; a profile may pick x64-ml4)."""
    if env.raster_arch:
        return env.raster_arch
    # no OS declared: this machine's own, as the GPU bucket's (an Apple-silicon Mac's)
    return "arm64" if chrome_ranges.arm_cpu(gpu.profile_os(env), _architecture(env)) else "x64-ml3"


def _architecture(env: BrowserEnvironmentConfig) -> str:
    return env.client_hints.architecture if env.client_hints else ""


def raster_vendor(env: BrowserEnvironmentConfig) -> str | None:
    """The CPU vendor whose x86 reciprocal estimates the profile computes with (patch 0071): the profile's, else
    Intel's (every x86 Mac's, and most PCs'): never the host's own, so a profile draws its canvas alike on an AMD and an
    Intel host (a moved profile's alpha blending differed); none for an arm64 class, which has no x86 estimates."""
    if raster_arch(env) == "arm64":
        return None
    return env.raster_vendor or "intel"


def audio_arch(env: BrowserEnvironmentConfig) -> str | None:
    """WebAudio's code paths of the identity's device class (patch 0034): arm64 for Android and an "arm"
    architecture, arm64-apple for macOS without "x86" (Apple Silicon: arm64's with the Mac's Biquad, patch 0056), else
    x64-avx (Windows, Linux and Intel Mac computers); None for iOS, whose WebAudio is WebKit's, not Blink's."""
    if env.audio_arch:
        return env.audio_arch
    os_name = gpu.profile_os(env)  # none declared: this machine's own, as raster_arch's
    arch = env.client_hints.architecture if env.client_hints else ""
    if os_name == "ios":
        return None
    if os_name == "macos" and arch != "x86":
        return "arm64-apple"
    if os_name == "android" or arch == "arm":
        return "arm64"
    return "x64-avx"


# Google's variations (lds.services.variations): the osname Chrome's seed fetch and the stock
# --fake-variations-platform take, per chrome_ranges.target_os
VARIATIONS_PLATFORM = {"windows": "win", "macos": "mac", "android": "android", "linux": "linux", "chromeos": "chromeos"}


def google_chrome(env: BrowserEnvironmentConfig) -> bool:
    """The profile presents Google Chrome (its Client Hints' own brand, patch 0060): the browser that joins Google's
    variations studies and sends X-Client-Data; Edge, Brave, Opera and the rest do not use Google's seed, nor does a
    fork that sends Chrome's brand with the reduced User-Agent's hints (reduced_hints: Vanadium)."""
    ch = env.client_hints
    own = bool(ch and ch.brand == "Google Chrome") and not reduced_hints(env)
    return own and chrome_ranges.target_os(env) in VARIATIONS_PLATFORM


def reduced_hints(env: BrowserEnvironmentConfig) -> bool:
    """High-entropy Client Hints taken from Chrome's reduced User-Agent ("Android 10; K": model K, platformVersion
    10.0.0), not the device's: a fork's (Vanadium's patches 0135, 0167: Chrome's brand, no variations); Chrome itself
    sends the phone's model and Android version."""
    ch = env.client_hints
    return bool(ch and ch.platform == "Android" and ch.model == "K")


def xhe_aac(env: BrowserEnvironmentConfig) -> bool:
    """Whether Chrome plays xHE-AAC on the presented system: macOS, Windows 11 22H2 (platformVersion 15) and Android 9
    up (GetPlatformSupportedAudioDecoderConfigs of each)."""
    os_name = api_platform(env)
    major = (env.client_hints.platform_version if env.client_hints else "").split(".")[0]
    least = {"windows": 15, "android": 9}.get(os_name or "")
    return os_name == "macos" or (least is not None and major.isdigit() and int(major) >= least)


def hardware_video(env: BrowserEnvironmentConfig) -> str | None:
    """--lds-hardware-video for a device whose media_grid has a hardware encoder: the system, and its encoder's own
    configurations where they were measured."""
    if not any("1" in cells for row, cells in (env.media_grid or {}).items() if row.startswith("hw_encode/")):
        return None
    system = {"macos": "mac", "android": "android", "windows": "win"}.get(api_platform(env) or "")
    return system and ":".join([system, *([",".join(env.hardware_video)] if env.hardware_video else [])])


def ai_models(env: BrowserEnvironmentConfig) -> bool:
    """Whether the presented Google Chrome can fetch its built-in language model (LanguageModel and Summarizer answer
    "downloadable"): macOS and Windows with 16 GB of memory and four cores, Chrome's own requirement."""
    enough = (env.device_memory or 0) >= 16 and (env.hardware_concurrency or 4) >= 4
    return google_chrome(env) and api_platform(env) in ("macos", "windows") and enough


def sends_gpc(env: BrowserEnvironmentConfig) -> bool:
    """Sec-GPC and navigator.globalPrivacyControl: a Google Chrome identity never sends them, as real Chrome does not;
    Brave and the other identities follow the profile's setting."""
    return bool(env.global_privacy_control) and not google_chrome(env)


def windows_os_version(platform_version: str) -> str:
    """base::SysInfo's Windows version for UA-CH's platformVersion (the UniversalApiContract major: 13 and up Windows
    11, 1-10 Windows 10, 0 earlier)."""
    # shortcut: one build per contract major (the newest release that has it), not the device's own update level;
    # take the device's build when a capture has it
    major = int(platform_version.split(".")[0] or 0)
    for least, build in ((19, "10.0.26100"), (15, "10.0.22621"), (13, "10.0.22000"), (10, "10.0.19045"),
                         (8, "10.0.18363"), (7, "10.0.17763"), (1, "10.0.17134")):  # fmt: skip
        if major >= least:
            return build
    return "6.3.9600"


def variations_client(env: BrowserEnvironmentConfig) -> dict[str, str]:
    """The device's own client state Google's studies are filtered by (patch 0073): its form factor, CPU class, OS
    version and, on Android, its model."""
    os_name, ch = chrome_ranges.target_os(env), env.client_hints
    out = {
        "form_factor": "phone" if env.mobile else "tablet" if os_name == "android" else "desktop",
        "cpu": "arm64" if raster_arch(env.model_copy(update={"raster_arch": None})) == "arm64" else "x86_64",
    }
    if ch and ch.platform_version:
        out["os_version"] = windows_os_version(ch.platform_version) if os_name == "windows" else ch.platform_version
    if os_name == "android" and ch and ch.model:
        out["hardware_class"] = ch.model[:64]
    return out


def variations_flags(
    env: BrowserEnvironmentConfig, features: Iterable[str], seed: Path | None, country: str | None
) -> list[str]:
    """Google Chrome's variations for a Chrome identity with Google's seed of its platform (`seed`, a
    --variations-test-seed-path file): the stock switches that apply it as Chrome stable of that platform (channel,
    platform, the exit's country) and the device's own client state (patch 0073); none without a seed (as a fresh
    Chrome before its first fetch)."""
    if not google_chrome(env) or seed is None:
        return []
    flags = [
        f"--variations-test-seed-path={seed}",
        "--fake-variations-channel=stable",
        f"--fake-variations-platform={VARIATIONS_PLATFORM[chrome_ranges.target_os(env) or 'linux']}",
    ]
    if country and len(country) == 2 and country.isalpha():
        flags.append(f"--variations-override-country={country.lower()}")
    if "variations_client" in features:
        doc = json.dumps(variations_client(env), separators=(",", ":"))
        flags.append("--lds-variations-client=" + base64.b64encode(doc.encode()).decode())
    return flags


def default_nan(env: BrowserEnvironmentConfig) -> str:
    """The default NaN of the identity's device class: ARM's (sign bit clear) for Android, iOS, an "arm" architecture
    and macOS without "x86" (Apple Silicon), else x86's (sign bit set), this host's own."""
    if env.default_nan:
        return env.default_nan
    return "arm" if raster_arch(env.model_copy(update={"raster_arch": None})) == "arm64" else "x86"


def libm(env: BrowserEnvironmentConfig) -> str | None:
    """The C library the identity's OS computes with, where LDS has it: bionic for Android; for macOS, whose libm is
    closed, CORE-MATH's correctly rounded float functions WebAudio's output depends on (cr, patch 0056). Windows keeps
    glibc: UCRT's log2f and exp2f share arm-optimized-routines' code with it, its log10f and powf are its own."""
    os_name = chrome_ranges.target_os(env)
    return env.libm or {"android": "bionic", "macos": "cr"}.get(os_name or "")


# The OS whose text rendering a Chromium identity gets (patch 0033); iOS has none of its own in Chromium (Apple's)
FONT_PLATFORM = {"android": "android", "macos": "mac", "ios": "mac", "windows": "win"}
# Chrome's generic family defaults on macOS and Windows in English (chrome/app/resources/locale_settings_{mac,win}.grd,
# exit_locale.font_defaults); Android uses Linux's own
GENERIC_FONTS: dict[str, dict[str, str]] = {p: t[""] for p, t in exit_locale.font_defaults().items()}


def generic_fonts(env: BrowserEnvironmentConfig) -> dict[str, str]:
    """Chrome's generic families on the identity's OS in its UI locale (Chrome's locale of the profile's), by pref name
    "<generic>.<script>": the defaults and the locale's translations; none for the UI locale's own script, whose text
    then takes the Common script's (Chrome registers none: Chrome 158 on Windows in de draws lang="ru" monospace
    in fixed.Cyrl's Courier New, in ru or uk in Consolas). A list (",Noto Sans JP,...,Meiryo,Yu Gothic") is the first
    of its families the identity has, else its first, as Chrome's browser picks among the machine's fonts at start
    (gfx::FontList::FirstAvailableOrFirst: Yu Gothic, and "Noto Serif JP", whose text Blink draws in the standard
    family, on a Windows without the Japanese supplemental fonts); handed to Blink as a list, LDS's text took another
    font for it. A family the machine lacks is the standard family of its script: Chrome draws that (FontFallbackList
    asks the system for the generic's own name, which DirectWrite and CoreText do not have, then -webkit-standard),
    where LDS's fontconfig would answer the name serif or monospace itself (on Windows in Japanese: serif in
    MingLiU-ExtB's Latin where Chrome draws Yu Gothic)."""
    table = exit_locale.font_defaults().get(font_platform(env) or "")
    if not table:
        return {}
    ui = exit_locale.chrome_locale(env.locale or env.languages[0], chrome_ranges.target_os(env))
    own = exit_locale.ui_script(ui)
    out = {k: v for k, v in {**table[""], **table.get(ui, {})}.items() if k.split(".")[1] != own}
    if not (names := identity_families(env)):
        return out  # no list of the machine's fonts: Blink takes a list's first family it has
    have = {_family_key(f) for f in names}

    def first(value: str) -> str:
        listed = [n.strip() for n in value.split(",") if n.strip()] if value.startswith(",") else [value]
        return next((n for n in listed if _family_key(n) in have), listed[0])

    out = {k: first(v) for k, v in out.items()}
    standard = {k.split(".")[1]: v for k, v in out.items() if k.startswith("standard.") and _family_key(v) in have}
    for key in [k for k, v in out.items() if k.endswith(".Zyyy") and _family_key(v) not in have]:
        # a script without its own entry takes Common's, missing there: that script's standard (ko's cursive Gungsuh
        # is Times New Roman for Cyrillic text, Malgun Gothic for Latin)
        for script in standard:
            out.setdefault(f"{key.split('.')[0]}.{script}", out[key])
    return {
        k: v if _family_key(v) in have else standard.get(k.split(".")[1], standard.get("Zyyy", v))
        for k, v in out.items()
    }


def identity_families(env: BrowserEnvironmentConfig) -> list[str]:
    """The font families a session of the identity can draw: its set's (and the names its aliases give), else its OS's
    preset where this host is another OS (font_presets.identity_fonts: a stock install in English), else this host's
    (an identity of this host's OS without a set); on Windows with its files' other names."""
    from lds.services import font_presets  # here: font_presets imports this module

    fonts = env.fonts or font_presets.identity_fonts(env)
    names = [*fonts.families, *fonts.aliases] if fonts is not None else sorted(host_families())
    return [*names, *font_presets.windows_names(names)] if font_platform(env) == "win" else names


@functools.cache
def host_families() -> frozenset[str]:
    """This host's font families (fc-list, else fontconfig's library: Windows, macOS); empty without either. Read
    once per process: a font installed later counts after a restart."""
    argv = ["fc-list", "--format", "%{family}\\n"]
    try:
        out = (
            subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout
            if shutil.which("fc-list")
            else platform_fontconfig.emulate(argv)[1]
        )
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    names = (n.replace("\\", "").strip() for line in out.splitlines() for n in re.split(r"(?<!\\),", line))
    return frozenset(names) - {""}


# The family system-ui resolves to: Android's default family, Windows' message font; macOS's system font file
# (SF Pro, the user's own copy) under the names its file may have
SYSTEM_FONT = {
    "android": ("sans-serif",),
    "win": ("Segoe UI",),
    # BlinkMacSystemFont: Device Lab's alias of the library's SF ("System Font", hidden by its own name)
    "mac": (".AppleSystemUIFont", "SF Pro", "SF NS", "BlinkMacSystemFont"),
}

FONT_PLATFORM_TEXT = {
    "android": "Chrome on Android's FreeType parameters (slight autohinting, subpixel positioning, no LCD), text "
    "gamma 1.4 and contrast 0, and its font metric rules (--lds-font-platform, patch 0033)",
    "mac": "Chrome on macOS: unhinted outlines at subpixel positions, sRGB text gamma, contrast 0, and its ascent, "
    "x-height, character width, advance, glyph box, Apple Color Emoji and synthetic bold rules (--lds-font-platform, "
    "patch 0033); CoreText itself does not run here",
    "win": "Chrome on Windows: unhinted outlines at subpixel positions, ClearType's RGB subpixels, sRGB text gamma, "
    "contrast 1, and its character width rules (--lds-font-platform, patch 0033); DirectWrite itself does not run "
    "here",
}


def font_platform(env: BrowserEnvironmentConfig) -> str | None:
    """The OS whose text parameters and metric rules the identity's text gets (patch 0033); None for Linux and
    ChromeOS identities, whose text is this host's own."""
    return env.font_platform or FONT_PLATFORM.get(chrome_ranges.target_os(env) or "")


def tcp_signature(env: BrowserEnvironmentConfig) -> str | None:
    """The TCP SYN signature of the OS the profile presents (lds.network.tcpfp.SIGNATURES), Android's by its link (the
    tcp_rmem Android sets on mobile data and on Wi-Fi) and on Wi-Fi by the vendor's window scale (tcp_window_scale);
    None for Linux and ChromeOS, whose SYN is a Linux host's own."""
    os_name = chrome_ranges.target_os(env)
    if os_name == "android":
        link = connection(env)
        if link is not None and link.type == "cellular":
            return "android-cellular"
        return f"android-wifi-{env.tcp_window_scale}" if env.tcp_window_scale in (9, 10) else "android-wifi"
    return os_name if os_name in tcpfp.SIGNATURES else None


def system_font_family(env: BrowserEnvironmentConfig, families: list[str]) -> str | None:
    """The family for the stock --system-font-family (system-ui, form controls): the platform's, when the profile's
    font set has it; Windows' Segoe UI always, as Chrome there names it whatever the set has (else a Windows
    identity's system-ui is serif)."""
    have = {"".join(f.split()).casefold(): f for f in families}
    names = SYSTEM_FONT.get(font_platform(env) or "", ())
    found = next((have[k] for n in names if (k := "".join(n.split()).casefold()) in have), None)
    return found or (names[0] if font_platform(env) == "win" else None)


# Chrome on Windows' CSS system font keywords (layout_theme_font_provider_win.cc): menu, status-bar and small-caption
# take NONCLIENTMETRICS' fonts, Windows 10's and 11's default Segoe UI 9 pt (12 px at 96 dpi); caption, icon and
# message-box Blink's DefaultGUIFont, Arial at the default font size, as on every platform
WINDOWS_SYSTEM_FONTS = {k: SystemFont(family="Segoe UI", size=12) for k in ("menu", "small-caption", "status-bar")}


def system_fonts(env: BrowserEnvironmentConfig) -> dict[str, SystemFont] | None:
    """--lds-system-fonts' keywords for a profile with Windows' text (patch 0033): the device's captured ones over
    Chrome on Windows' defaults; None for another platform's text (this build's own: Arial at the default size)."""
    if font_platform(env) != "win":
        return None
    return {**WINDOWS_SYSTEM_FONTS, **(env.system_fonts or {})}


def system_fonts_switch(fonts: Mapping[str, SystemFont]) -> str:
    """patch 0033's --lds-system-fonts value: keyword:family:px,... (SystemFont has no comma or colon)."""
    return ",".join(f"{k}:{f.family}:{f.size:g}" for k, f in sorted(fonts.items()))


def screens_doc(screens: Sequence[ScreenDetail]) -> list[dict[str, Any]]:
    """patch 0041's --lds-screens document: each screen's rect, available area, ratio, depth, label and kind."""
    return [
        {"x": s.rect.x, "y": s.rect.y, "w": s.rect.width, "h": s.rect.height, "ax": s.avail.x, "ay": s.avail.y,
         "aw": s.avail.width, "ah": s.avail.height, "dpr": s.device_scale_factor, "depth": s.color_depth,
         "label": s.label, "internal": s.internal, "primary": s.primary, "current": s.current}
        for s in screens
    ]  # fmt: skip


def platform_aliases(env: BrowserEnvironmentConfig, families: list[str]) -> dict[str, str]:
    """Family names Chrome on the identity's OS resolves itself: BlinkMacSystemFont to the macOS system font."""
    system = system_font_family(env, families)
    mac = system and system != "BlinkMacSystemFont" and font_platform(env) == "mac"
    return {"BlinkMacSystemFont": system} if system and mac else {}


@functools.cache
def host_cpu_flags() -> frozenset[str]:
    """This host's CPU flags (/proc/cpuinfo; Windows: CPUID, lds.platform.windows); empty where it cannot be read."""
    if sys.platform == "win32":
        from lds.platform import windows

        return windows.cpu_flags()
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    line = next((ln for ln in text.splitlines() if ln.startswith("flags")), "")
    return frozenset(line.partition(":")[2].split())


def cpu_missing(value: str, needs: dict[str, tuple[str, ...]]) -> list[str]:
    """The instructions `value` needs that this host's CPU lacks. An arm64 host (an Apple Silicon Mac) runs arm64's
    own code paths, which the x86 model needs AVX2 and FMA for."""
    if value == "arm64" and platform.machine().lower() in ("arm64", "aarch64"):
        return []
    have = host_cpu_flags()
    return [f for f in needs.get(value, ()) if f not in have]


# The Widevine CDM (args.gn) and the switch that registers its component (patch 0030), which a profile then has
WIDEVINE = frozenset({"widevine", "widevine_switch"})
# Features with nothing for the backend to pass: the patch applies them with another feature's switch, or always.
BUILD_ONLY_FEATURES = frozenset(
    {
        "webgpu_masked",  # patch 0006's masked rule, now behind webgpu_adapter_masked's switch
        "hardware_frames",  # patch 0195: decoded frames as the hardware decoders of --lds-media-grid give them
        "hevc_encoder",  # patch 0196: HEVC Main encoded where --lds-media-grid says the device's hardware does
        "fonts_unlisted",  # patch 0197: queryLocalFonts() leaves out what the profile's fontconfig says (UNLISTED_RULE)
        "arm_resampler",  # patch 0198: sounds converted between sample rates as the CPU of --lds-audio-arch does
        "device_color_order",  # patch 0199: WebCodecs' frames of pictures in an Android device's byte order
        "gzip_header",  # patch 0192: CompressionStream's gzip names the OS of --lds-api-platform (Windows 10, macOS 19)
        # patch 0127 with --lds-font-fallback: an Android identity's generic families as Chrome on Android resolves
        # them (FontFallbackList's -webkit-standard is the text's own generic: cursive's Cyrillic via fonts.xml)
        "android_generic_families",
        "profile_noise_v3",  # patch 0007: the v3 rules come with the same --lds-farbling-seed
        "profile_noise_v4",  # patch 0095: the keyed pairs (no low-bit mask gives the class's values back), same seed
        "webgl_caps_samples_max",  # patch 0020: no format lists a sample count above --lds-webgl-caps' MAX_SAMPLES
        "webgl_caps_samples_one",  # patch 0020: a device's sample count 1 (Direct3D 11's) listed also on Vulkan
        "noise_source_snapshot",  # patch 0079: a 2D canvas as a source carries --lds-farbling-readback's noise
        "noise_source_transfer",  # patch 0079: and a 2D OffscreenCanvas's transferToImageBitmap
        "fontconfig_sbix_color",  # patch 0100: fontconfig's scanner finds the sbix table (Apple Color Emoji in colour)
        "fontconfig_stable_sort",  # patch 0112: FcFontSort orders equal scores as glibc on every OS (fallback ties)
        "coretext_hvgl",  # patch mac-0100: PingFang's hvgl outlines count as outlines on macOS (CoreText draws them)
        # patch 0128 with --lds-font-platform=mac: an hvgl face's outlines (PingFang off a Mac) from native/hvgl
        "hvgl_outlines",
        # patch 0129 with --lds-font-platform=mac: the system font's fallback at the text's weight and size, Han
        # after it in .PingFang UI SC's face and instance, a face after a bold primary emboldened, as Chrome on macOS
        "coretext_weight_fallback",
        "coretext_pingfang_ui",
        "coretext_fallback_bold",
        # patch 0132 with --lds-font-platform=mac: Han a content language's face lacks falls back as without the
        # language (Chrome's CoreText fallback takes none), ja's and ko's serif standards cascade to Songti SC
        "coretext_han_language",
        # patch 0133 with --lds-font-platform=mac: what .PingFang UI SC lacks after the system font in TC's face,
        # else HK's; the DOM's 2x device size band at 28 px; below 18 px the fallback family's Regular face
        "coretext_pingfang_regions",
        "coretext_device_band",
        "noise_readback_webgl",  # patch 0101: with --lds-farbling-readback a WebGL canvas reads with the 2D rule
        "noise_parallel_rows",  # patch 0103: a large read's noise in bands of rows on up to 3 helper threads
        "noise_audio_realtime",  # patch 0086: --lds-noise-surfaces' audio_realtime (the launch refuses it without)
        "webrtc_mdns_host",  # patch 0003: one mDNS host candidate behind the relay (the manager keeps "default")
        "webrtc_mdns_direct",  # patch 0092: --lds-webrtc-placeholder, passed by the manager without the relay
        "webrtc_placeholder_ipv6",  # patch 0117: the placeholder network drops IPv6 (the manager keeps the IPv6 port)
        "webtransport_udp_relay",  # patch 0018: WebTransport through the same --lds-quic-relay
        "child_switches",  # patch 0014: every --lds-* switch reaches every child process
        "file_cameras",  # patch 0065: --lds-file-cameras, passed by the cameras manager (chromium_fake_capture)
        "camera_formats",  # patch 0067: --lds-file-cameras "formats", the device's camera modes (manager)
        "audio_devices",  # patch 0066: --lds-audio-devices, the virtual microphone as a WAV and the speakers' name
        "audio_live",  # patch 0068: --lds-audio-devices' ring microphone and silent output format (browser manager)
        # patch 0077: the audio service opens a microphone of --lds-audio-devices at the profile's format, also when it
        # processes the sound itself (Windows, macOS), not at this machine's default input's
        "audio_input_format",
        # patch 0085: --lds-audio-devices' groupId classes and Windows's communications entries, and the output's
        # latency (AudioContext.outputLatency), passed by the browser manager
        "audio_device_groups",
        "audio_output_latency",
        "camera_live",  # patch 0069: --lds-file-cameras' ring camera, a stream's newest frame (cameras manager)
        "camera_photo",  # patch 0096: --lds-file-cameras "photo", the device camera's ImageCapture state (manager)
        "camera_rotation",  # patch 0110: --lds-file-cameras "rotation", a phone's frames turned to its screen (manager)
        # patch 0131, no switch: a camera's Stop reaches the browser before its source restarts, applyConstraints()
        # resolves with its new settings' size (getSettings() as on an unloaded device)
        "capture_settings_order",
        "audio_echo_modes",  # patch 0098: --lds-audio-devices' echo_canceller; no remote-only echo mode on Android
        "switch_validation",  # patch 0014: an unknown or malformed --lds-* switch stops the browser (exit 64)
        "switch_tables",  # patch 0019: the startup check's chain tables (lds_switches_<g|p|c>.inc)
        "swiftshader_msaa",  # patch 0025: 2, 8 and 16 samples behind the same --lds-swiftshader=limits
        "swiftshader_point_lod",  # patch 0023: points to 1024, a LOD bias to 126 behind the same switch
        "swiftshader_viewport",  # patch 0023: viewports reported to 65536 (drawn to 16384) behind the same switch
        "swiftshader_buffers",  # patch 0183, WebGPU buffer tiers in limits mode
        "swiftshader_webgpu_limits",  # patch 0029: WebGPU's highest tiers behind the same --lds-swiftshader=limits
        "swiftshader_affinity",  # patch 0093: SwiftShader's threads on the process's CPUs (manager: cpu_cores)
        "proprietary_codecs",  # args.gn: H.264 and AAC as in Google Chrome
        "metric_compat_gate",  # patch 0037: no metric-compatible substitute with --lds-font-platform=mac|win
        "hidden_substitutes",  # patch 0037: Skia drops a substitute asked by its own name (fontconfig_hidden)
        "hidden_substitutes_listed",  # patch 0037: nor queryLocalFonts() nor local() names such a substitute
        "local_exact_android",  # patch 0037: local()'s names exact but for case with --lds-font-platform=android too
        "font_optical_size",  # patch 0064 with --lds-font-platform=mac: a local font's opsz is its size (CoreText)
        "han_cascade",  # patch 0099 with --lds-font-platform=mac: Han after a font in the face CoreText's cascade takes
        "coretext_cascade",  # patch 0111 with --lds-font-platform=mac: other scripts through CoreText's cascade lists
        "coretext_symbols",  # patch 0113: the cascade's .Apple Symbols Fallback as Apple Symbols and Zapf Dingbats
        "coretext_glyph_bounds",  # patch 0119 with --lds-font-platform=mac: outline bounds from CoreText's 64 px path
        "coretext_weights",  # patch 0120 with --lds-font-platform=mac: a fallback face by CoreText's weight traits
        "wasm_number_nan",  # patch 0036: --lds-arm-default-nan also where a JavaScript number becomes a Wasm float
        "arm_math",  # patch 0146: --lds-arm-default-nan uses AArch64 LLVM libc math on FMA3 hosts
        "apple_css_math",  # patch 0147: --lds-libm=cr also selects Mac double CSS math
        "arm_wasm",  # patch 0141, --lds-arm-default-nan also selects ARM Wasm operations
        "webrtc_high",  # patch 0142, --lds-webrtc-codecs with a High profile
        "webrtc_hevc",  # patch 0150: HEVC reception and captured levels with --lds-webrtc-codecs
        "windows_audio_period",  # patch 0170
        "audio_encoder_defaults",  # patch 0171
        "widevine_audio",  # patch 0172
        "offline_hyphenation",  # patch 0173
        "android_manifest",  # patch 0174
        "hevc_configuration",  # patch 0175
        "android_ice",  # patch 0176
        "lan_ice",  # patch 0176: the placeholder network has a home address on every system, Wi-Fi but on Windows
        "client_sockets",  # patch 0177
        "clipboard_text",  # patch 0178
        "editing_gestures",  # patch 0179
        "editing_shortcuts",  # patch 0180
        "ipv4_only_gathering",  # patch 0181
        "android_audio_period",  # patch 0149: Android's interactive and RTC output periods
        "mac_audio_period",  # patch 0143, --lds-api-platform=mac uses CoreAudio's buffer limit
        "profile_hyphenation",  # patch 0151: Mac dictionaries and Android Polish via --lds-api-platform
        "bionic_path_length",  # patch 0152: --lds-libm=bionic for Blink path traversal
        "mac_hyphenation",  # patch 0144, --lds-api-platform=mac limits Minikin dictionaries
        "mali_shader_arithmetic",  # patch 0186, the Mali mode of shader_arithmetic
        "mali_vulkan_shaders",  # patch 0187, Vulkan shader options for the Mali class
        "mali_rasterization",  # patch 0188, wide lines and subpixel grid
        "metal_remainder",  # patch 0189, fused floating-point remainder on Metal
        "apple_shader_round",  # patch 0145, Metal rounding of exact halves with math_precise
        "native_endings",  # patch 0156, native Blob and File text
        "platform_modifiers",  # patch 0157, keyboard, selection and navigation
        "mac_layout",  # patch 0158, focus ring, system font and low-latency canvas
        "platform_dates",  # patch 0159, date and time controls
        "platform_sampling",  # patch 0160, profiler interval
        "android_page",  # patch 0161, viewport hints and browser bindings
        "platform_font_names",  # patch 0162, family aliases and spacing
        "arm_simd_nan",  # patch 0163, ARM default NaNs in Wasm SIMD
        "linked_hlsl",  # patch 0165, translated source after linking
        "form_controls",  # patch 0155, --lds-api-platform=mac|win: form controls without Linux's own style sheet
        "coretext_miss_cache",  # patch 0135: remember absent PostScript names during CoreText fallback
        "coretext_emoji_large",  # patch 0121 with --lds-font-platform=mac: an emoji beyond 256 px as Skia measures it
        "coretext_hidden",  # patch 0122 with --lds-font-platform=mac: CoreText's hidden faces, no page names them
        "coretext_times",  # patch 0122: a missing Times stays absent even when Times New Roman is present
        "coretext_optical_size_css",  # patch 0123 with --lds-font-platform=mac: opsz is the CSS size, not 2x's
        # patch 0124 with --lds-font-platform=mac: a face after the system font at its request's specified size (one
        # per size, as Chrome on macOS makes it each time) and a variable font's advances as CoreText's (no rounding)
        "coretext_fallback_optical_size",
        "coretext_variable_advances",
        # patch 0125 with --lds-font-platform=mac: CoreText's advances of a static face (units * (size / upem), a
        # float), through an 'avar' map (on the 16.16 coordinate) and of a gvar-only face (a 16.16 fraction of the
        # em); a collection's face keeps its opsz (hidden faces); system-ui at the CSS weight and width; a hidden
        # variable face at the named instance of the CSS weight's CoreText trait
        "coretext_static_advances",
        "coretext_avar_advances",
        "coretext_gvar_advances",
        "coretext_collection_optical_size",
        "coretext_system_weight",
        "coretext_hidden_weight",
        "libm_cr_tanh",  # patch 0114 with --lds-libm=cr: Math.tanh is CORE-MATH's (Apple's tanh is not reproduced)
        "arm64_frames",  # patch 0115: an ARM device gets ARM64's JS frames (--js-flags=--lds-arm64-frames)
        # patch 0116 with --lds-audio-arch=arm64-apple: vector_math's Conv, Vsvesq, Zvmul and Vsma as Accelerate's vDSP
        # computes them on Apple Silicon (the convolver's sums, the reverb's normalization, Vsma's fused add)
        "audio_vdsp_apple",
        # patch 0118 with --lds-libm=cr: macOS's exp10f (powf(10, x)), log10f, exp2f and log2f, all 2^32 floats
        "libm_apple",
        "font_fallback_win",  # patch 0102 with --lds-font-platform=win: Chrome on Windows' fallback families first
        "font_family_suffix_win",  # patch 0104 with --lds-font-platform=win: "Arial Narrow" as Chrome on Windows
        "hint_reliant_linear",  # patch 0105 with --lds-font-platform=win/mac: a tricky font's linear advances
        "design_advances_win",  # patch 0106 with --lds-font-platform=win: DirectWrite's float-scaled design advances
        "gdi_advances_win",  # patch 0107 with --lds-font-platform=win: GDI-classic advances of a bitmap-strike font
        # patch 0041 with --lds-viewport/--lds-mobile/--lds-screen: a phone's window is its screen (outerWidth/Height),
        # fullscreen shows the screen, a desktop page's popup keeps its window.open size
        "mobile_window",
        "fullscreen_viewport",
        "popup_viewport",
        "window_pixels",  # a window's pixels inside its DIP bounds: outerWidth/outerHeight at a fractional scale
        # with --lds-screen pages see one screen (isExtended false, getScreenDetails() one), whatever this host's
        # monitors are, and no screen change event when one is plugged in or moved to
        "screen_single",
        "window_chrome",  # patch 0049 with --lds-api-platform=android: no window.chrome.app, as Chrome on Android
        "android_process_key",  # patch 0043 with --lds-api-platform=android: native key code 0xE5 gives keyCode 229
        "codecs_deny_decode",  # patch 0051 with --lds-codecs-deny: no decoder for those codecs, playback fails
        # patch 0075 with --lds-media-caps: no prefer-hardware decoder for a codec the device decodes in software
        "media_hw_none",
        # patch 0081 with an Apple GPU's --lds-angle-shader-output: PVRTC1 decoded to RGBA8 in ANGLE's Vulkan backend
        "angle_pvrtc",
        # patch 0078: on arm64 the profile's audio rule by a table of its key's bytes (same output, half the cost)
        "noise_audio_table",
        # patch 0080: headless (no display: Windows or macOS over SSH, a service) sends a headed window's User-Agent,
        # not HeadlessChrome (which pages take for a bot); --user-agent instead would blank the high-entropy hints
        "headless_ua",
        # patch 0082: while a screencast (the live view) runs, a hidden page (a minimized window) goes on painting
        "screencast_hidden",
        "barcode_decoder",  # patch 0061 with --lds-barcode-formats: detect() decodes the device's formats (zxing-cpp)
        # patch 0062 with --lds-api-platform=android: Android's chooser-only date and time fields (platform_flags)
        "android_date_chooser",
    }
)


def chromium_flags(env: BrowserEnvironmentConfig, features: Iterable[str] = ()) -> list[str]:
    flags = [f"--lang={env.locale or env.languages[0]}"]
    # patch 0094 moves the languages mid-session through the profile's prefs (profile_prefs' intl), which
    # --accept-lang (a command-line pref, above the user's) would pin to the start's
    if "languages_live" not in features:
        flags.append(f"--accept-lang={','.join(env.languages)}")
    # an unbranded build (args.gn is_official_build=false) applies fieldtrial_testing_config.json unless told not to
    # (variations_field_trial_creator.cc ShouldUseFieldTrialTestingConfig): features stay at their defaults, Chrome
    # stable's control group
    flags.append("--disable-field-trial-config")
    if env.user_agent:
        flags.append(f"--user-agent={env.user_agent}")
    size = env.viewport or env.screen
    if w := desktop_window(env):  # a desktop window's outer size and position (a phone's window is the screen)
        flags += [f"--window-size={w.width},{w.height}", f"--window-position={w.x},{w.y}"]
    elif size:
        flags.append(f"--window-size={size.width},{size.height}")
    if env.device_scale_factor:
        flags.append(f"--force-device-scale-factor={env.device_scale_factor}")
    if env.keep_active:  # timers, rendering and occluded windows run as in a foreground tab
        flags += [
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ]
    if env.webgl == "swiftshader":
        flags += ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
    elif env.webgl in ("gpu", "auto"):
        # this host's GPU, and SwiftShader where Chromium cannot use one: from 159 Chromium falls back to software
        # WebGL only with this switch (before, by itself), else a page gets no WebGL context at all
        flags.append("--enable-unsafe-swiftshader")
    elif env.webgl == "disabled":
        flags += ["--disable-webgl", "--disable-webgl2"]
    if env.webgl_caps and not env.webgl_caps.webgl2 and env.webgl != "disabled":
        flags.append("--disable-webgl2")  # HTML canvas only; OffscreenCanvas needs patch 0005 (webgl_caps)
    if not env.quic:
        flags.append("--disable-quic")  # no HTTP/3: every request uses TCP (and the profile's proxy, if any)
    if env.tls_min_version:
        flags.append(f"--ssl-version-min={env.tls_min_version}")
    if env.audio_output and env.audio_output.buffer_frames:  # the device's AudioContext.baseLatency (Pulse output)
        flags.append(f"--audio-buffer-size={env.audio_output.buffer_frames}")
    js_flags = []
    stack = env.js_stack_kb or (ANDROID_STACK_KB if android(env) else None)
    if stack:
        js_flags.append(f"--stack-size={stack}")
        if env.js_arm64_frames:
            js_flags.append("--lds-arm64-frames")
    if android(env):
        js_flags.append(f"--wasm-stack-switching-stack-size={ANDROID_STACK_KB}")
        # The stock switch counts megapixels (four bytes per pixel). Android limits a
        # decoded image to RAM / 25 bytes, or three megapixels on low-end devices.
        if ram := physical_memory(env):
            flags.append(f"--max-decoded-image-size-mb={3 if ram <= 1024 else round(ram / 100)}")
    if sys.platform.startswith("linux") and libm(env) == "cr" and "libm" not in env.host_classes:
        # V8 159's alternate pow uses LLVM libc's accurate double implementation,
        # including constant folding and optimized calls (ARM FMA with patch 0146).
        js_flags.append("--no-use-std-math-pow")
    if android(env) and "physical_memory" in features and (memory := physical_memory(env)) and memory < 8192:
        # V8 uses a smaller young generation on phones below its high-end threshold.
        semi = 2 if memory <= 1024 else 4 if memory <= 2048 else 8
        js_flags.append(f"--max-semi-space-size={semi}")
    if js_flags:
        flags.append(f"--js-flags={' '.join(js_flags)}")
    if env.portable_rendering:  # Skia's baseline code paths, not this CPU's; 2D canvas rasterized on the CPU
        flags += ["--disable-skia-runtime-opts", "--disable-accelerated-2d-canvas"]
    if env.disable_background_networking:  # both are in chrome_switches.cc of Chromium 157
        flags.append("--disable-background-networking")
        if not env.enable_widevine:  # the Widevine CDM is a component: the updater brings it (a build with widevine)
            flags.append("--disable-component-update")
    if env.enable_widevine or not env.disable_background_networking:  # the component updater runs
        # its downloads through the browser's network stack, so the profile's proxy: on Windows and macOS Chromium
        # hands them to BITS or a background URL session, which fetch from this machine's address past the proxy
        flags.append("--component-updater=disable-background-downloads")
    # Chromium reads only the last --enable-features / --disable-features: one feature here, more by disable_features
    if env.webgpu == "disabled":  # GPU process refuses WebGPU: requestAdapter() resolves null, navigator.gpu stays
        flags.append("--disable-features=WebGPUService")
    enable = ["GlobalPrivacyControlForce"] if sends_gpc(env) else []  # Sec-GPC and navigator's
    if env.reduce_accept_language:  # stock: navigator.languages its first language only (navigator_language.cc)
        enable.append("ReduceAcceptLanguage")
    if webgpu_software(env, features) and "webgpu_canvas_gl" not in features:
        # An older build's only shared-image backing for a WebGPU canvas on the CPU adapter is Vulkan's (Linux), which
        # also moves Skia's raster onto Vulkan; patch 0028's GL texture (webgpu_canvas_gl) keeps every 2D canvas on GL
        flags.append("--use-vulkan=swiftshader")
        enable.append("Vulkan")
    aac = aac_encoder(env, features)  # MediaRecorder's and WebCodecs' AAC as Chrome on the identity's OS has it
    if aac and not sys.platform.startswith(("darwin", "win")):
        enable.append("PlatformAudioEncoder")  # stock feature; this Linux build's encoder is FFmpeg's (patch 0097)
    if scrollbars(env) == "overlay":  # stock: the page's scrollbars take no room
        # mode/overlay, not "device": on macOS that follows this Mac's preferred scroller style (mac-0049 makes the
        # feature off by default there, as on Linux, so classic is the build's own)
        enable.append("OverlayScrollbar:mode/overlay")
    if enable:
        flags.append(f"--enable-features={','.join(enable)}")
    if env.netinfo == "4g":  # the network quality estimator reports its typical 4G values to pages and hints
        flags.append("--force-effective-connection-type=4G")
    settings = pointer_settings(env)  # the profile's pointer and hover, in every renderer's settings
    if (e := editing(env)) is not None:  # the platform's selection and caret movement (stock setting)
        edit = f"editingBehaviorType={EDITING_TYPE[e]},selectTrailingWhitespaceEnabled={str(e == 'win').lower()}"
        if e == "mac":
            edit += ",smartInsertDeleteEnabled=true"
        elif e == "win":
            edit += ",showContextMenuOnMouseUp=true"
        settings = f"{settings},{edit}" if settings else edit
    if android(env):
        # Apply to every WebView, including cross-site subframes without a main-frame widget.
        settings = ",".join(filter(None, (settings, "forceAndroidOverlayScrollbar=true")))
    if _touch(env):  # touch events and a touch screen
        flags += ["--touch-events=enabled", f"--blink-settings=maxTouchPoints={env.max_touch_points},{settings}"]
    elif settings:
        flags.append(f"--blink-settings={settings}")
    if motion := reduced_motion(env):  # the browser's own preference: media query and Sec-CH-Prefers-Reduced-Motion
        flags.append(f"--force-prefers-{'' if motion == 'reduce' else 'no-'}reduced-motion")
    if env.ip_family == "ipv4":  # WebRTC gathers no IPv6 candidates (third_party/webrtc/pc/peer_connection.cc)
        flags.append(f"--force-fieldtrials={WEBRTC_NO_IPV6}")  # the only forced trial: Chromium reads the last switch
    if env.disable_background_networking:  # what --disable-background-networking leaves on in Chromium 157
        flags = disable_features(flags, *QUIET_START)
        flags = disable_features(flags, *QUIET_START_ON, switch="--enable-features")
    if env.webgl == "swiftshader":  # stock: Chrome on Windows and macOS rasters pages and 2D canvases with Skia
        flags = disable_features(flags, "SkiaGraphite")  # Graphite on Dawn over this GPU; Ganesh on ANGLE: SwiftShader
    # Chrome's FencedFramesDeprecation / Disabled group where the device's Chrome was in it (its own window keys). The
    # browser feature, so content/child/runtime_features.cc turns it off after Blink's platform overrides too.
    if (env.api_features or {}).get("FencedFrames") is False:
        flags = disable_features(flags, *FENCED_FRAMES_DEPRECATION)
    if api_platform(env) in {"android", "macos", "windows"}:
        flags = disable_features(flags, "SecurePaymentConfirmationBrowser", switch="--enable-features")
    if api_platform(env) == "android":
        flags = disable_features(
            flags,
            "ApproximateGeolocationPermission",
            "AdditionalDelayMainJob:AdditionalDelay/100ms",
            switch="--enable-features",
        )
        flags = disable_features(
            flags,
            "InstallElement",
            "WebAppInstallation",
            "WebAudioRemoveAudioDestinationResampler",
            "SerialPortConnected",
        )
    if not trust_anchor_ids(env):  # Brave's and Samsung Internet's ClientHello: 16 extensions
        flags = disable_features(flags, "TLSTrustAnchorIDs")
    if not aac and sys.platform.startswith(("darwin", "win")):  # Chrome on Linux and ChromeOS has no AAC encoder
        flags = disable_features(flags, "PlatformAudioEncoder")
    return flags


# The systems whose microphones have the platform's echo canceller in Chrome (echoCancellation "all" among the
# capabilities: every Mac and Android capture; Chrome on Windows, Linux and ChromeOS lists none of it here)
ECHO_CANCELLER_SYSTEMS = frozenset({"macos", "android"})


def echo_canceller(env: BrowserEnvironmentConfig, own: bool | None = None) -> bool:
    """Whether the profile's microphones have the platform's echo canceller (patch 0098): the profile's own choice
    (MediaConfig.echo_canceller, a capture's), else its OS's (ECHO_CANCELLER_SYSTEMS)."""
    return own if own is not None else chrome_ranges.target_os(env) in ECHO_CANCELLER_SYSTEMS


# The systems whose Chrome records AAC (MediaRecorder "audio/mp4; codecs=mp4a.40.2", WebCodecs' AAC) with the
# platform's encoder (media::kPlatformAudioEncoder: AudioToolbox, Media Foundation, MediaCodec); Linux and ChromeOS
# have none
AAC_SYSTEMS = frozenset({"macos", "windows", "android"})


def aac_encoder(env: BrowserEnvironmentConfig, features: Iterable[str] = ()) -> bool:
    """Whether the profile's Chromium encodes AAC: an identity of AAC_SYSTEMS on a Mac or Windows host (the
    platform's encoder), or on Linux with patch 0097 (aac_encoder: FFmpeg's). A Linux build without it has none, so
    the identity's AAC stays off there (its MIME answers say so: capabilities.media_type_answers)."""
    # a profile without an identity (desktop-linux: "the browser as it is on this host") presents this host's own OS:
    # on Windows its MediaRecorder had no AAC while its User-Agent said Windows (round 12)
    own = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
    if (chrome_ranges.target_os(env) or own) not in AAC_SYSTEMS:
        return False
    return sys.platform.startswith(("darwin", "win")) or "aac_encoder" in set(features)


FENCED_FRAMES_DEPRECATION = (
    "FencedFrames",
    "FencedFramesAPIChanges",
    "FencedFramesAutomaticBeaconCredentials",
    "FencedFramesCrossOriginAutomaticBeaconData",
    "FencedFramesCrossOriginEventReporting",
    "FencedFramesLocalUnpartitionedDataAccess",
    "FencedFramesReportEventHeaderChanges",
    "FencedFramesSrcPermissionsPolicy",
)

WEBRTC_NO_IPV6 = "WebRTC-IPv6Default/Disabled/"  # stock WebRTC field trial, read through base::FieldTrialList
# Browsers whose ClientHello has no Trust Anchor IDs extension (0xca34, net::features::kTLSTrustAnchorIDs): 16
# extensions where Chrome's 158 has 17 (JA4 t13d1516h2 against t13d1517h2): Brave 158 on a Mac, Samsung Internet 29
# and 30 on Android through the capture page's echo
NO_TRUST_ANCHOR_IDS = frozenset({"Brave", "Samsung Internet", "Samsung Browser"})  # Samsung Internet 30: "Browser"


def trust_anchor_ids(env: BrowserEnvironmentConfig) -> bool:
    """Whether the ClientHello carries Trust Anchor IDs: env.tls_trust_anchor_ids, else not for an identity whose brand,
    brand list or UA names Brave or Samsung Internet (Brave's UA is Chrome's: only its brands name it)."""
    if env.tls_trust_anchor_ids is not None:
        return env.tls_trust_anchor_ids
    ch = env.client_hints
    names = {ch.brand, *(b.brand for b in ch.brands or [])} if ch else set()
    return not (names & NO_TRUST_ANCHOR_IDS or "SamsungBrowser/" in (env.user_agent or ""))


# Chromium 157 features that reach Google within a second of a start, which --disable-background-networking and
# --disable-component-update do not stop; each only stops a request nobody asked for:
QUIET_START = (
    "NetworkTimeServiceQuerying",  # clients2.google.com/time/1/current (components/network_time/)
    "PreconnectToSearch",  # a socket to the search engine at start and every minute (search_engine_preconnector.cc)
    # www.google.com/async/folae?udm=50, AI Mode eligibility (components/omnibox/browser/aim_eligibility_service.cc):
    # at start, and at the first cookie jar and account events after it; still at sign-in and on an AI Mode URL
    "AimServerRequestOnStartupEnabled",
    "AimEligibilityServiceIdentityImprovements",
)
# ... and those turned on: accounts.google.com/ListAccounts at every start without a Google cookie (the field-trial
# testing config enabled this, so it showed only with --disable-field-trial-config; signin_switches.cc)
QUIET_START_ON = ("SkipListAccountsWithoutGaiaCookies",)


def disable_features(flags: list[str], *names: str, switch: str = "--disable-features") -> list[str]:
    """`flags` with `names` added to their one --disable-features (or `switch`: Chromium reads only the last one)."""
    old = [f.partition("=")[2] for f in flags if f.startswith(switch + "=")]
    return [*(f for f in flags if not f.startswith(switch + "=")), f"{switch}=" + ",".join([*old, *names])]


# ---- the web API set of the platform a profile presents -----------------------------------
# The OS a profile presents (chrome_ranges.target_os) -> its key in runtime_enabled_features.json5 and its
# --lds-api-platform value. Linux is the build's own set; Chrome on iOS is WebKit, not Blink.
API_PLATFORMS = {
    "android": ("Android", "android"),
    "macos": ("Mac", "mac"),
    "windows": ("Win", "win"),
    "chromeos": ("ChromeOS", "chromeos"),
}
# The Blink runtime features whose status differed by platform in Chromium 157 (lds-build.json "blink_features", written
# by build.sh from the tree's runtime_enabled_features.json5) that make up the web API set: an interface, method,
# attribute, permission name or CSS keyword a page can detect. Each was checked in Chromium 157 to be safe in either
# state on Linux. Not here, so left as on Linux: platform UI and rendering internals, some of whose other state needs
# code this Linux build lacks (PagePopup and InputMultipleFieldsUI reach a NOTREACHED, or a chooser only Android has),
# and ChromeOS-only services (SmartCard, WebPrinting, HandwritingRecognition, DeviceAttributes, ...).
API_FEATURES = frozenset(
    {
        "AIPromptAPI", "AIPromptAPIMultimodalInput", "AISummarizationAPI", "TranslationAPI",
        "ApproximateGeolocationWebVisibleAPI", "AriaActions", "AriaNotify", "AudioOutputDevices", "BarcodeDetector",
        "CaptureController", "CapturedSurfaceControl", "CapturedSurfaceResolution", "CaptureHandle", "ComputePressure",
        "ContactsManager", "ContactsManagerExtraProperties", "ContentIndex", "CSSAccentColorKeyword",
        "CSSSystemAccentColor", "DigitalGoods", "DigitalGoodsV2_1", "DisplayCutoutAPI", "DocumentPictureInPictureAPI",
        "DocumentPictureInPicturePreferInitialPlacement", "DocumentPictureInPictureUserActivation", "ElementCapture",
        "EyeDropperAPI", "FileHandling", "FileSystemObserver", "FontAccess", "GetDisplayMedia", "InstallElement",
        "MediaCapture", "UseLowQualityInterpolation",
        "MediaStreamTrackWebSpeech", "NavigatorContentUtils", "NetInfoDownlinkMax", "NotificationConstructor",
        "NotificationContentImage", "OrientationEvent", "RegionCapture", "RemotePlaybackBackend",
        "RTCDiagnosticLogging", "WebBluetooth", "WebHID", "WebNFC", "WebShare", "WebSpeechRecognitionContext",
        "WebSpeechUnspokenPunctuation", "WebSpeechTimestamps", "WebAppInstallation", "WebAudioBypassOutputBuffering",
        # the same everywhere in the json5, set per device by Device Lab (api_features): Chrome turns them by field
        # trial (navigator.globalPrivacyControl, document.browsingTopics: kBrowsingTopics, XSLTProcessor: kXSLT)
        "GlobalPrivacyControlApi", "TopicsAPI", "XSLT",
    }
)  # fmt: skip
# Turned on by the embedder, not by the json5 status: chrome_content_renderer_client.cc enables Web Share on these.
EMBEDDER_FEATURES = {"WebShare": ("Android", "ChromeOS", "Mac", "Win")}
# On Linux nothing binds their browser service and the first call would end the renderer (a bad mojo message):
# only a build with patch 0040 (feature api_platform) answers them, so only it gets them. WebNFC: its permission is
# denied on Linux, but DevTools can grant it, and then NDEFReader asks for the NFC service Linux does not bind.
NEEDS_API_PLATFORM = frozenset({"WebShare", "DigitalGoods", "DigitalGoodsV2_1", "WebNFC"})
# Android's chooser-only date and time fields (InputMultipleFieldsUI is "test" there): on Linux their chooser is a
# service only Android binds (the first one would end the renderer); patch 0062 (feature android_date_chooser) opens
# the calendar popup in its place, so only a build with it gets them.
ANDROID_DATE_FIELDS = "InputMultipleFieldsUI"
# content/child/runtime_features.cc turns these off below an Android version (SDK P = Android 9, SDK U = Android 14).
ANDROID_BELOW = {
    "DisplayCutoutAPI": 9,
    "EyeDropperAPI": 17,
    "UnboundedElement": 14,
    "UnsafeUnboundedElementOnTheOpenWeb": 14,
    "UnsafeEscapingUnboundedElementOnTheOpenWeb": 14,
}


def api_platform(env: BrowserEnvironmentConfig) -> str | None:
    """The OS whose web API set the profile gets: the one it presents, when Chrome there has another set than Linux."""
    os_name = chrome_ranges.target_os(env)
    return os_name if os_name in API_PLATFORMS else None


def build_api_key(info: dict[str, Any] | None) -> str:
    """The json5 platform key of a build's own API set, from its lds-build.json "platform" (a Linux build without)."""
    return {"windows": "Win", "macos": "Mac"}.get(str((info or {}).get("platform")), "Linux")


def blink_features(
    env: BrowserEnvironmentConfig, table: Any, features: frozenset[str], build: str = "Linux"
) -> tuple[list[str], list[str]]:
    """(enable, disable): the Blink runtime features that make the build's own API set (json5 key `build`) the
    presented platform's, from the build's table ({json5 platform key: [features stable there]}); nothing without a
    table, for the build's own platform or one LDS does not know."""
    os_name = api_platform(env)
    key = API_PLATFORMS[os_name][0] if os_name else "Linux" if chrome_ranges.target_os(env) == "linux" else build
    own = {f: on for f, on in (env.api_features or {}).items() if f in API_FEATURES}  # the device's own, Device Lab
    if (key == build and not own) or not isinstance(table, dict):  # the device's own apply on every host's build
        return [], []

    def stable(key: str) -> set[str]:
        listed = table.get(key)
        own = {f for f in listed if isinstance(f, str)} if isinstance(listed, list) else set()
        return (own | {f for f, keys in EMBEDDER_FEATURES.items() if key in keys}) & API_FEATURES

    want, base = stable(key), stable(build)
    want = (want - {f for f, on in own.items() if not on}) | {f for f, on in own.items() if on}
    if "api_platform" not in features or os_name is None:  # no --lds-api-platform answers them (platform_flags)
        want -= NEEDS_API_PLATFORM
    older: set[str] = set()  # off on the presented Android version
    major = env.client_hints.platform_version.split(".")[0] if env.client_hints else ""
    if os_name == "android" and major.isdigit():
        older = {f for f, below in ANDROID_BELOW.items() if int(major) < below}
    elif os_name == "android":
        older.add("EyeDropperAPI")
    off = {ANDROID_DATE_FIELDS} if os_name == "android" and "android_date_chooser" in features else set()
    # the device's own state both ways, also where the build's set agrees: Google's variations seed turns some of them
    # by field trial (ForcedOn_GlobalPrivacyControlApi gave navigator.globalPrivacyControl a device did not have)
    seeded_on = (want & {f for f, on in own.items() if on}) - older
    seeded_off = {f for f, on in own.items() if not on}
    return sorted((want - base - older) | seeded_on), sorted((base - want) | older | off | seeded_off)


def api_set(env: BrowserEnvironmentConfig, table: Any, features: frozenset[str], build: str = "Linux") -> set[str]:
    """The API_FEATURES a session of this profile has on: the build's own set (json5 key `build`, with what the
    embedder turns on there), changed by blink_features."""
    enable, disable = blink_features(env, table, features, build)
    listed = table.get(build) if isinstance(table, dict) else None
    own = {f for f in listed if isinstance(f, str)} if isinstance(listed, list) else set()
    own |= {f for f, keys in EMBEDDER_FEATURES.items() if build in keys}
    return ((own & API_FEATURES) - set(disable)) | set(enable)


def platform_flags(env: BrowserEnvironmentConfig, info: dict[str, Any]) -> list[str]:
    """The stock --enable/--disable-blink-features of the presented platform's API set (they may repeat: Chromium
    joins every occurrence) and, with patch 0040, --lds-api-platform for its answers."""
    features = frozenset(info.get("features") or [])
    enable, disable = blink_features(env, info.get("blink_features"), features, build_api_key(info))
    # The record query is experimental on 159. A returned cell (even unsupported)
    # establishes that the device accepts the enum. Throws and timeouts have no row.
    if "media_grid" in features and any(k.startswith("encode_record/") for k in env.media_grid or {}):
        enable.append("MediaCapabilitiesEncodingInfo")
    flags = [f"--enable-blink-features={','.join(enable)}"] if enable else []
    flags += [f"--disable-blink-features={','.join(disable)}"] if disable else []
    if (os_name := api_platform(env)) and "api_platform" in features:
        flags.append(f"--lds-api-platform={API_PLATFORMS[os_name][1]}")
    return flags


# blink::mojom::PointerType / HoverType values of a touch screen (coarse pointer, no hover), as DevTools touch
# emulation sets them (pointer_settings of a phone); Chromium reads only the last --blink-settings, so nothing else may
# use that switch.
TOUCH_SETTINGS = "primaryPointerType=2,availablePointerTypes=2,primaryHoverType=1,availableHoverTypes=1"


# Permission names for Chromium's one "sensors" permission (Generic Sensor API and the devicemotion/deviceorientation
# events); a page queries it under each of them.
SENSOR_PERMISSIONS = ("accelerometer", "gyroscope", "magnetometer")

# Profile permission names -> Chromium 157 content settings (content_settings_registry.cc, '-' as '_'). Chromium has no
# setting for clipboard-write and screen-wake-lock (it always grants them) and no prompt for the two in NO_PROMPT.
CONTENT_SETTINGS = {
    "geolocation": "geolocation",
    "notifications": "notifications",
    "camera": "media_stream_camera",
    "microphone": "media_stream_mic",
    "clipboard-read": "clipboard",
    "midi": "midi_sysex",  # Web MIDI asks for midi_sysex since BlockMidiByDefault
    "background-sync": "background_sync",
    "persistent-storage": "durable_storage",
    **dict.fromkeys(SENSOR_PERMISSIONS, "sensors"),
    "idle-detection": "idle_detection",
    "local-fonts": "local_fonts",
    "window-management": "window_placement",
    "storage-access": "storage_access",
    "payment-handler": "payment_handler",
}
NO_PROMPT = frozenset({"background_sync", "payment_handler"})
_SETTING = {"granted": 1, "prompt": 3, "denied": 2}  # ContentSetting ALLOW, ASK, BLOCK; in order of strictness


def permission_overrides(env: BrowserEnvironmentConfig, permissions: dict[str, str]) -> dict[str, str]:
    """The profile's permissions as the runtime applies them, over the device's blocked ones (blocked_permissions):
    block_sensors denies the sensors whatever is set."""
    own = {**dict.fromkeys(env.blocked_permissions or [], "denied"), **permissions}
    return {**own, **dict.fromkeys(SENSOR_PERMISSIONS, "denied")} if env.block_sensors else own


def unapplied_permissions(permissions: dict[str, str]) -> list[str]:
    """`name=value` of the permissions Chromium has no content setting for (permission_prefs skips them)."""
    return sorted(
        f"{n}={v}"
        for n, v in permissions.items()
        if (n not in CONTENT_SETTINGS and v != "granted") or (v == "prompt" and CONTENT_SETTINGS.get(n) in NO_PROMPT)
    )


def permission_prefs(permissions: dict[str, str]) -> dict[str, Any]:
    """The permissions as Chromium content settings, merged into Default/Preferences before launch (no DevTools).

    Each is a `*,*` (every site) exception: Chromium never stores one itself (its defaults live in
    default_content_setting_values), so LDS owns that key and None removes it once the profile no longer sets the
    permission. A per-site choice made in the browser is more specific and wins. Defaults cannot carry it: Chromium
    refuses ALLOW as the camera and microphone default. The three sensor names are one setting: the strictest wins.
    """
    order = list(_SETTING)
    chosen: dict[str, str] = {}
    for name, value in permissions.items():
        cs = CONTENT_SETTINGS.get(name)
        if cs is None or (value == "prompt" and cs in NO_PROMPT):
            continue
        if cs not in chosen or order.index(value) > order.index(chosen[cs]):
            chosen[cs] = value
    exceptions = {
        cs: {"*,*": {"setting": _SETTING[chosen[cs]]} if cs in chosen else None}
        for cs in sorted(set(CONTENT_SETTINGS.values()))
    }
    return {"profile": {"content_settings": {"exceptions": exceptions}}}


def shader_precision(env: BrowserEnvironmentConfig) -> str | None:
    """What mediump and lowp compute with on SwiftShader: the profile's choice, else binary16 for a profile that shows
    Android (mobile GPUs compute them so), highp for Windows (ANGLE's Direct3D 11 backend has no reduced precision and
    reports them as highp); None: SwiftShader's own (reported as binary16, computed in fp32, as ANGLE's Vulkan
    backend reports them on every GPU, the Linux buckets' backend)."""
    return env.shader_precision or {"android": "fp16", "windows": "highp"}.get(chrome_ranges.target_os(env) or "")


def webgl_render(env: BrowserEnvironmentConfig) -> WebGLRender:
    """What SwiftShader draws with: the profile's choices, else dithering for a profile that shows
    Android (ANGLE's Android behaviour), weights of 8 bits rounded to nearest and GPU-accuracy math."""
    r = env.webgl_render or WebGLRender()
    return WebGLRender(
        dither=r.dither if r.dither is not None else chrome_ranges.target_os(env) == "android",
        filter_bits=8 if r.filter_bits is None else r.filter_bits,
        filter_floor=r.filter_floor,
        math=r.math is not False,
        math_precise=r.math_precise,
        tan_rcp=r.tan_rcp,
        uniform_alignment=r.uniform_alignment,
        packed_rgba8=r.packed_rgba8,
    )


def render_items(r: WebGLRender, features: Iterable[str] = ()) -> list[str]:
    """--lds-swiftshader-render's items for `r` (patch 0027; its math modes with swiftshader_math_modes)."""
    modes = "swiftshader_math_modes" in features
    items = (["math_precise"] if modes and r.math_precise else ["math"]) if r.math else []
    if modes and r.tan_rcp:
        items.append("tan_rcp12")
    if r.filter_bits:
        items.append(f"filter{r.filter_bits}{'floor' if r.filter_floor else ''}")
    return items


def uniform_alignment(env: BrowserEnvironmentConfig) -> int:
    """WebGL2 range alignment, with a class default only for known renderers."""
    if env.webgl_render and env.webgl_render.uniform_alignment is not None:
        return env.webgl_render.uniform_alignment
    ident = env.webgl_identity
    renderer = (ident.unmasked_renderer or ident.renderer or "") if ident and ident.mode != "host" else ""
    if gpu.gpu_vendor(renderer) == "apple" or (
        chrome_ranges.target_os(env) == "android" and re.search(r"\b(?:Mali|Tegra)\b", renderer, re.I)
    ):
        return 16
    return 256


def swiftshader_flags(env: BrowserEnvironmentConfig, features: frozenset[str]) -> list[str]:
    """SwiftShader as the device's GPU class, for a launch that renders on it (env.webgl as
    gpu.resolve left it): its raised limits and sample counts when the profile's are above its stock ones (patches
    0023, 0025; --lds-webgl-caps lowers them to the profile's), binary16 mediump/lowp (patch 0024) or highp ones
    (stock switch, reported as highp by patch 0024), the extensions of its ext mode (patch 0025) and parallel compile
    (stock ANGLE feature) when the profile's allow-lists name them, its drawing as a GPU's (patch 0027,
    stock emulateDithering)."""
    if env.webgl != "swiftshader":
        return []
    native = "webgl" in env.host_classes  # Device Lab: SwiftShader's own drawing and precision, no GPU class
    modes, precision = [], None if native else shader_precision(env)
    if (
        not native
        and "shader_arithmetic" in features
        and env.webgl_identity
        and (arithmetic := gpu.shader_arithmetic(env.webgl_identity.model_dump()))
    ):
        modes.append(arithmetic)
        if arithmetic == "mali" and env.shader_precision is None:
            precision = "fp16"
    if not native and "swiftshader_ubo" in features and (alignment := uniform_alignment(env)) < 256:
        modes.append(f"ubo{alignment}")
    if not native and "packed_targets" in features:
        renderer = env.webgl_identity.unmasked_renderer if env.webgl_identity else None
        backend = gpu.shader_output(renderer) or ""
        # Metal uses native packed formats on Apple GPU family 1 and up.
        # ANGLE D3D11 disables B5G6R5 on AMD. Other driver limits come from the device.
        metal = backend.startswith("msl:") and backend != "msl:apple"
        packed = env.webgl_render.packed_rgba8 if env.webgl_render else {}
        for name, suffix in (("RGB565", "565"), ("RGBA4", "4444"), ("RGB5_A1", "5551")):
            if packed.get(name, metal or (backend == "hlsl:amd" and name == "RGB565")):
                modes.append(f"rgba8_{suffix}")
    webgpu = env.webgpu_caps if webgpu_software(env, features) else None  # its adapter is SwiftShader's too
    if webgpu and webgpu.subgroup_sizes and "swiftshader_subgroups" in features:
        lo, hi = webgpu.subgroup_sizes
        modes.append(f"sg{lo}-{hi}")
    # limits (and ext) change WebGL's SwiftShader as well: --lds-webgl-caps lowers what the profile names, the
    # validator warns about the rest (webgpu_changes_webgl)
    if (gpu.raises_limits(env.webgl_caps) or gpu.raises_webgpu_limits(webgpu)) and "swiftshader_limits" in features:
        modes.append("limits")
    if precision == "fp16" and "swiftshader_fp16" in features:
        modes.append("fp16")
    gained = gpu.gained_extensions(env.webgl_caps, "swiftshader_ext") or gpu.gained_webgpu_features(webgpu, features)
    mali_uniforms = "mali" in modes and "mali_vulkan_shaders" in features
    if (gained or mali_uniforms) and "swiftshader_ext" in features:
        modes.append("ext")
    flags = [f"--lds-swiftshader={','.join(modes)}"] if modes else []
    render = WebGLRender(dither=False, math=False) if native else webgl_render(env)
    if env.webgl_render is None:
        # Device Lab supplies measured modes. A renderer-only identity can use
        # the same class defaults without overriding an explicit render profile.
        if "apple" in modes:
            render.math_precise = True
        elif "mali" in modes:
            render.tan_rcp = True
            if mali_uniforms:
                render.dither = True
    if (items := render_items(render, features)) and "swiftshader_render" in features and not native:
        flags.append(f"--lds-swiftshader-render={','.join(items)}")
    # the device's worker threads (patch 0072): how WebGL's and WebGPU's work spreads across them shows their count
    if env.hardware_concurrency and "swiftshader_threads" in features:
        flags.append(f"--lds-swiftshader-threads={min(env.hardware_concurrency, 16)}")
    # the only ANGLE feature switches LDS sends; Chromium reads only the last of each, so one list
    if precision == "highp" and "angle_precision_highp" in features:
        flags.append("--disable-angle-features=enablePrecisionQualifiers")
    enable = ["enableParallelCompileAndLink"] if gpu.gained_extensions(env.webgl_caps, "swiftshader_parallel") else []
    if render.dither:  # RGB565, RGBA4 and RGB5_A1 dithered as ANGLE does on Android
        enable.append("emulateDithering")
    if enable:
        flags.append(f"--enable-angle-features={','.join(enable)}")
    return flags


def webgpu_software(env: BrowserEnvironmentConfig, features: Iterable[str]) -> bool:
    """WebGPU on SwiftShader's Vulkan adapter at Chromium's safe level (patch 0028): a launch with WebGPU
    on whose WebGL renders on SwiftShader (no GPU here, or chosen), where stock Chromium offers no adapter at all."""
    return env.webgpu != "disabled" and env.webgl == "swiftshader" and "webgpu_software" in features


def webgpu_caps_doc(env: BrowserEnvironmentConfig, features: frozenset[str]) -> dict[str, Any] | None:
    """The --lds-webgpu-caps document (patch 0028): the profile's features, limits and canvas format; on SwiftShader a
    masked or device identity's adapter is a GPU's, so no fallback adapter (isFallbackAdapter false). WebGPU off: the
    canvas format only (navigator.gpu stays and answers getPreferredCanvasFormat, as Chrome without an adapter does).
    None: nothing."""
    if "webgpu_caps" not in features:
        return None
    doc: dict[str, Any] = env.webgpu_caps.model_dump(exclude_none=True) if env.webgpu_caps else {}
    doc.pop("subgroup_sizes", None)  # a SwiftShader mode, outside the caps document
    if not doc.get("limits"):
        doc.pop("limits", None)
    ident = env.webgl_identity
    if webgpu_software(env, features) and ident and ident.mode != "host":
        doc["fallback"] = False
    if "canvas_format" not in doc and (os_name := chrome_ranges.target_os(env)):
        # Chromium's compile-time choice for the presented platform, not this build's (whose swap buffers may differ)
        doc["canvas_format"] = "rgba8unorm" if os_name in ("android", "linux", "chromeos") else "bgra8unorm"
    if env.webgpu == "disabled":  # else a Windows identity on Linux reads Linux's rgba8unorm
        doc = {k: v for k, v in doc.items() if k == "canvas_format"}
    return doc or None


def device_surface_flags(
    env: BrowserEnvironmentConfig, features: frozenset[str], camera: str | None = None
) -> list[str]:
    """patches 0044-0048: the device's sensors, battery, link, cameras' facing (`camera`: the
    profile's v4l2loopback camera name), voices, speech recognition outcome and WebAuthn answers."""
    import base64
    import json

    def b64(doc: Any) -> str:
        return base64.b64encode(json.dumps(doc, ensure_ascii=False).encode()).decode()

    flags = []
    if "sensors" in features:
        flags.append(f"--lds-sensors={sensors_switch(env)}")
    if (b := battery_status(env)) and "battery_status" in features:
        flags.append(f"--lds-battery={b.level:g},{int(b.charging)},{b.rate:g},{int(b.times)}")
    if (c := connection(env)) and "connection" in features:
        flags.append(f"--lds-connection={c.type},{'inf' if c.downlink_max is None else f'{c.downlink_max:g}'}")
    if (facing := camera_facing(env, camera)) and "camera_facing" in features:
        flags.append(f"--lds-camera-facing={b64(facing)}")
    voices = speech_voices(env)
    if voices is None and sys.platform in ("win32", "darwin"):  # none, as the Linux build: not this machine's
        voices = []  # SAPI or AVSpeechSynthesizer voices (win-0047, mac-0047)
    if voices is not None and "speech_voices" in features:
        flags.append(f"--lds-speech-voices={b64([v.model_dump() for v in voices])}")
    if "speech_recognition" in features:  # nobody speaks to the device; this build has no Google speech key
        flags.append("--lds-speech-recognition=no-speech")
    if "webauthn_answers" in features:
        flags.append(f"--lds-webauthn={b64(webauthn(env).model_dump(exclude_none=True))}")
    return flags


def gpu_canvas(env: BrowserEnvironmentConfig) -> bool:
    """Whether a launch's 2D canvases are drawn on this host's GPU, as Chrome draws them on a device with one: WebGL
    renders there too (gpu.resolve has settled "auto"). A canvas a page reads often (willReadFrequently, or Chrome's
    own switch after repeated reads) stays on the CPU, in the device class's raster."""
    return env.webgl == "gpu" and not env.portable_rendering


def native_flags(env: BrowserEnvironmentConfig, features: frozenset[str], camera: str | None = None) -> list[str]:
    """Switches understood by the LDS patches (see native/chromium/patches)."""
    import base64
    import json

    flags = device_surface_flags(env, features, camera) + platform_media_flags(env, features)
    meta = ua_metadata(env)
    # an older patch 0001 sends no brands for a list left out: no Client Hints then (the row is UNSUPPORTED)
    if meta is not None and "client_hints" in features and ("ch_build_grease" in features or not build_brands(env)):
        if (full := meta.get("fullVersionList")) is not None:  # left out: the build's own full version too
            meta["fullVersion"] = next((b["version"] for b in full if b["brand"] == "Chromium"), "")
        elif env.client_hints and env.client_hints.full_version and "ch_full_version" in features:
            meta["fullVersion"] = env.client_hints.full_version  # patch 0060: the build's lists carry it too
        if env.client_hints and env.client_hints.brand and "ch_brand" in features:  # patch 0060: its brand's lists
            meta["brand"] = env.client_hints.brand
        flags.append("--lds-ua-metadata=" + base64.b64encode(json.dumps(meta).encode()).decode())
    if "ice_ports" in features and (os_name := chrome_ranges.target_os(env)):
        ports = "high" if os_name in ("macos", "windows", "ios") else "linux"
        flags.append(f"--lds-ice-ports={ports}")
    brands = env.client_hints.brands if env.client_hints else None
    if "href_translate" in features and (google_chrome(env) or any(b.brand == "Google Chrome" for b in brands or [])):
        flags.append("--lds-href-translate")
    if env.platform and "platform" in features:
        flags.append(f"--lds-platform={env.platform}")
    if env.vendor and "vendor" in features:
        flags.append(f"--lds-vendor={env.vendor}")
    if env.locale and "locale" in features:
        flags.append(f"--lds-locale={env.locale}")
    if env.hardware_concurrency and "hardware_concurrency" in features:
        flags.append(f"--lds-hardware-concurrency={env.hardware_concurrency}")
    if env.device_memory and "device_memory" in features:
        flags.append(f"--lds-device-memory={env.device_memory:g}")
    if env.color_depth and "color_depth" in features:
        flags.append(f"--lds-color-depth={env.color_depth}")
    if env.timezone and "timezone" in features:
        flags.append(f"--lds-timezone={env.timezone}")
    if env.keep_active and "keep_visible" in features:
        flags.append("--lds-keep-visible")
    if env.webgl_caps and "webgl_caps" in features:
        caps = webgl_caps_doc(env.webgl_caps, features)
        flags.append("--lds-webgl-caps=" + base64.b64encode(json.dumps(caps).encode()).decode())
    if env.webgl_max_contexts and "webgl_max_contexts" in features:
        flags.append(f"--lds-webgl-max-contexts={env.webgl_max_contexts}")
    if env.media_hw is not None and "media_hw" in features:
        flags.append(f"--lds-media-hw={','.join(env.media_hw)}")
    flags += swiftshader_flags(env, features)
    ident = env.webgl_identity
    # masked carries its bucket's strings once gpu.resolve picked one; without them WEBGL_debug_renderer_info goes
    bucket = bool(ident and ident.mode == "masked" and ident.unmasked_renderer)
    removed = bool(ident and ident.mode == "masked" and not bucket)
    if ident and ident.mode != "host" and "webgl_identity" in features:
        doc: dict[str, Any] = {"masked": True} if removed else ident.model_dump(exclude={"mode"}, exclude_none=True)
        if "gpu_power_preference" not in features:  # a build without patch 0126 answers every preference alike
            doc.pop("power", None)
        if bucket and "webgl_identity_debug_shaders" in features:  # Chrome offers it; shaders name this host's backend
            doc["debug_shaders"] = True
        # a device's (or the Apple bucket's) renderer: its backend's translation (patch 0026), or the session's own
        # when that is its backend
        shaders = (
            gpu.translated_shader(ident.unmasked_renderer, env.webgl, features)
            if ident.mode == "device" or bucket
            else None
        )
        if shaders and "webgl_identity_debug_shaders" in features:
            doc["debug_shaders"] = True
        if shaders == "output":
            flags.append(f"--lds-angle-shader-output={gpu.shader_output(ident.unmasked_renderer)}")
        if not removed and env.webgl == "swiftshader" and "webgl_identity_caveat" in features:
            doc["performance_caveat"] = False  # a GPU's identity: failIfMajorPerformanceCaveat succeeds as on one
        flags.append("--lds-webgl-identity=" + base64.b64encode(json.dumps(doc).encode()).decode())
    if env.noise == "profile" and env.noise_seed and "profile_noise" in features:
        flags.append(f"--lds-farbling-seed={env.noise_seed}")
        if env.noise_readback and "profile_noise_readback" in features:
            flags.append("--lds-farbling-readback")
        if env.noise_surfaces is not None and "noise_surfaces" in features:  # resolve fails closed without it
            flags.append(f"--lds-noise-surfaces={','.join(env.noise_surfaces) or 'none'}")
    if env.battery == "fixed" and "battery_fixed" in features:
        flags.append("--lds-battery-fixed")
    if env.webrtc_policy == "off" and "webrtc_off" in features:
        flags.append("--lds-webrtc-off")
    if env.strip_tracking_params and "strip_tracking_params" in features:
        flags.append("--lds-strip-tracking-params")
    if removed and "webgpu_adapter_masked" in features:
        flags.append("--lds-webgpu-masked")  # no bucket: empty GPUAdapterInfo too, as Firefox
    if webgpu_software(env, features):  # the stock switch: SwiftShader's Vulkan adapter, not Dawn's Null backend
        flags += ["--lds-webgpu-software", "--use-webgpu-adapter=swiftshader"]
    if gpu_caps := webgpu_caps_doc(env, features):
        flags.append("--lds-webgpu-caps=" + base64.b64encode(json.dumps(gpu_caps).encode()).decode())
    turned = env.screen_rotation in (90, 270) and "screen_rotation" in features
    if env.screen and "screen" in features:  # the screen at angle 0: patch 0041 turns it by --lds-screen-rotation
        w, h = (env.screen.height, env.screen.width) if turned else (env.screen.width, env.screen.height)
        flags.append(f"--lds-screen={w}x{h}")
    if env.screen and "screen" in features:  # patch 0041: the switches below need --lds-screen
        if env.screen_rotation and "screen_rotation" in features:
            flags.append(f"--lds-screen-rotation={env.screen_rotation}")
        if env.screens and "screens" in features:  # the device's several screens (getScreenDetails)
            flags.append("--lds-screens=" + base64.b64encode(json.dumps(screens_doc(env.screens)).encode()).decode())
        a = screen_avail(env)
        whole = a is None or (a.x, a.y, a.width, a.height) == (0, 0, env.screen.width, env.screen.height)
        if not whole and a and "screen_avail" in features:
            flags.append(f"--lds-screen-avail={a.x},{a.y},{a.width},{a.height}")
        if env.screen_label and "screen_label" in features:
            flags.append("--lds-screen-label=" + base64.b64encode(env.screen_label.encode()).decode())
        if env.screen_internal and "screen_label" in features:
            flags.append("--lds-screen-internal")
        if (offset := view_offset(env)) and "view_offset" in features:  # the page's place in the OS's frame
            flags.append(f"--lds-view-offset={offset[0]},{offset[1]}")
    if "viewport" in features:
        if env.viewport:
            flags.append(f"--lds-viewport={env.viewport.width}x{env.viewport.height}")
        if env.mobile:
            flags.append("--lds-mobile")  # patch 0041's phone switches below need it
            if (px := env.viewport_pixels) and env.viewport and "viewport_pixels" in features:  # patch 0130
                flags.append(f"--lds-viewport-px={px.width}x{px.height}")
            if (top := browser_controls(env)) and "browser_controls" in features:
                flags.append(f"--lds-browser-controls={top}")
            if (osk := virtual_keyboard(env)) and "virtual_keyboard" in features:
                flags.append(f"--lds-virtual-keyboard={osk}")
            if android(env) and "orientation_lock" in features:
                flags.append("--lds-orientation-lock")
            if android(env) and "soft_keyboard" in features:  # patch 0043
                flags.append("--lds-soft-keyboard")
    if (t := touch_input(env)) and "touch_input" in features:  # patch 0042
        flags.append(f"--lds-touch-input={t.radius:g},{t.force:g},{t.offset_x},{t.offset_y}")
    if (layout := keyboard_layout(env)) is not None and "keyboard_layout" in features:  # patch 0043
        encoded = base64.b64encode(json.dumps(layout, ensure_ascii=False).encode()).decode()
        flags.append(f"--lds-keyboard-layout={encoded if layout else 'none'}")
    if env.color_scheme and "color_scheme" in features:  # Chromium has no "no-preference": it reports light
        flags.append(f"--lds-color-scheme={'dark' if env.color_scheme == 'dark' else 'light'}")
    if env.forced_colors and "forced_colors" in features:
        flags.append(f"--lds-forced-colors={env.forced_colors}")
    if env.geolocation and "geolocation" in features:
        g = env.geolocation
        flags.append(f"--lds-geolocation={g.latitude},{g.longitude},{g.accuracy}")
    if env.keep_active and "keep_focused" in features:
        flags.append("--lds-keep-focused")
    if env.ip_family == "ipv4" and "ipv4_only" in features:  # A records only, no IPv6 connects (network service)
        flags.append("--lds-ipv4-only")
    if features >= WIDEVINE:  # patch 0030: the CDM's component, as every Chrome has it, allowed to play or not
        flags.append("--lds-widevine")
    if env.max_fps and "max_fps" in features and "frame_rate" not in features:  # patch 0016: lowers it only
        flags.append(f"--lds-max-fps={env.max_fps}")
    host = set(env.host_classes)  # Device Lab: classes left to this host (no switch)
    arch = raster_arch(env)  # every profile has one; a CPU without its instructions keeps its own (UNAVAILABLE)
    if "raster" not in host and "raster_arch" in features:
        if not cpu_missing(arch, raster_cpu(features)):
            flags.append(f"--lds-raster-arch={arch}")
        # the 2D canvas in the class's CPU raster (or, a CPU without it, this host's CPU raster), not on SwiftShader
        # (a stock switch; WebGL stays there): SwiftShader's GPU raster draws a page's 2x2 arc as no Chrome does,
        # every CPU raster as Chrome without GPU raster. On this host's GPU Chrome's own rule stays (gpu_canvas)
        if not env.portable_rendering and not gpu_canvas(env):
            flags.append("--disable-accelerated-2d-canvas")
    if "raster" not in host and (vendor := raster_vendor(env)) and "raster_vendor" in features:
        flags.append(f"--lds-raster-vendor={vendor}")
    lib = libm(env)
    if "libm" not in host and lib and LIBM_FEATURE[lib] in features and not cpu_missing(lib, LIBM_CPU):
        flags.append(f"--lds-libm={lib}")
    if env.font_render == "system" and "font_render_system" in features:  # CoreText, DirectWrite (macOS, Windows)
        flags.append("--lds-font-render=system")
    elif (fp := font_platform(env)) and "font_platform" in features and env.font_render == "portable":
        flags.append(f"--lds-font-platform={fp}")
        if fp == "win" and "font_suffix_exclusions" in features and env.fonts and env.fonts.windows_suffix_exclusions:
            flags.append("--lds-font-suffix-exclusions=" + ",".join(env.fonts.windows_suffix_exclusions))
        if (sf := system_fonts(env)) and "system_fonts" in features:  # patch 0033: font: menu, status-bar...
            flags.append(f"--lds-system-fonts={system_fonts_switch(sf)}")
    aa = audio_arch(env)
    if (
        "audio" not in host
        and aa
        and AUDIO_FEATURE.get(aa, "audio_arch") in features
        and not cpu_missing(aa, AUDIO_CPU)
    ):
        flags.append(f"--lds-audio-arch={aa}")
    # x86's is an x86 host's own; an arm64 host (Apple Silicon) is ARM already, the switch only adds its limits
    if "nan" not in host and default_nan(env) == "arm" and "default_nan" in features and not ARM_HOST:
        flags.append("--lds-arm-default-nan")
    return flags


def webgl_caps_doc(caps: WebGLCaps, features: frozenset[str]) -> dict[str, Any]:
    """The --lds-webgl-caps document: sample counts keyed by GL enum (ANGLE has no format names in a release build);
    a build without patch 0020 (webgl_caps_angle) gets only what 0005 reads, the size limits."""
    doc: dict[str, Any] = caps.model_dump(exclude={"precision", "samples", "webkit_limits"})
    if "webgl_caps_ext_params" not in features:  # an older 0020 does not lower them
        doc["limits"] = {k: v for k, v in caps.limits.items() if k not in EXT_PARAM_LIMITS}
    elif "webgl_caps_pls_reported" not in features:  # nor report the pixel local storage planes
        doc["limits"] = {k: v for k, v in caps.limits.items() if k != PLS_REPORTED}
    if "webgl_caps_angle" not in features:
        doc["limits"] = {k: v for k, v in caps.limits.items() if k in SIZE_LIMITS}
        return doc
    if caps.precision:
        doc["precision"] = caps.precision
    if caps.samples:
        doc["samples"] = {str(SAMPLE_FORMATS[f]): counts for f, counts in caps.samples.items()}
    return doc


# Switches whose values identify the profile (noise seed, GPU strings, Client Hints, coordinates): a build with the
# feature switches_file reads them from a 0600 file (--lds-switches-file) instead of the command line, which every
# local user can read in /proc/<pid>/cmdline (patch 0014).
FILE_SWITCHES = ("lds-farbling-seed", "lds-webgl-identity", "lds-ua-metadata", "lds-webgl-caps", "lds-geolocation",
                 "lds-webgpu-caps")  # fmt: skip
# The long device switches (feature switches_file_long, patches 0043-0053 with 0053's in_file rows): /proc shows a
# child process's command line only up to 4096 bytes, so with them on it the switches after them were cut off, and
# the network service's --lds-udp-relay could not be checked (every Chromium session with a proxy failed
# udp_relay_unguarded). Through the file they stay off every command line, as the device's values should.
# A phone's two cameras with their modes and photo state make --lds-file-cameras 3.2 KB, which failed every
# Android session so too; every switch a patch marks in_file is here (test_every_in_file_switch_is_moved).
LONG_FILE_SWITCHES = ("lds-font-fallback", "lds-system-colors", "lds-speech-voices", "lds-keyboard-layout",
                      "lds-webauthn", "lds-media-caps", "lds-media-grid", "lds-webrtc-codecs", "lds-file-cameras",
                      "lds-audio-devices")  # fmt: skip


V8_STACK_KB = 984  # desktop --stack-size
ANDROID_STACK_KB = 952  # v8/src/common/globals.h, 64-bit Android
# What a renderer's main thread holds of V8's stack (its environment, arguments and native frames) before a page's
# script recurses, in Chrome 158 (bytes: the stack less the warmed-up recursion's depth times its frame, 64 bytes on
# ARM64, 48 on x86-64), the mean of a timer task's and a page script's: macOS on Apple silicon 12352 (15551 on a MacBook
# Air M4, 15551 in a timer task on another Mac), Linux x86-64 7520 (the zygote's: 7296 and 7744), Windows x86-64 11560
# (12240 and 10880; the environment is not on its stack).
V8_STACK_BASE = {"macos": 12352, "linux": 7520, "windows": 11560}


def file_switches(flags: list[str], features: frozenset[str]) -> tuple[list[str], dict[str, str]]:
    """(the flags for the command line, {switch: value} for the switches file); all on the command line without
    the feature switches_file, the long ones without switches_file_long."""
    if "switches_file" not in features:
        return flags, {}
    names = FILE_SWITCHES + (LONG_FILE_SWITCHES if "switches_file_long" in features else ())
    moved = {}
    for f in flags:
        name, _, value = f.removeprefix("--").partition("=")
        if name in names:
            moved[name] = value
    out = [f for f in flags if f.removeprefix("--").partition("=")[0] not in moved]
    # V8's own stack (Device Lab: an ARM device on an ARM host, or ARM64's frames on x86-64, patch 0115) counts from the
    # renderer main thread's stack start, and on macOS its top holds the environment (these switches, patch 0014: 40 KB
    # of a Mac identity's voices) and the --lds-* switches every child gets: a page had 4 % less depth than the device
    # (14907 for 15551). It gets them back. Windows keeps both off the stack, and a Linux renderer is forked
    # from the zygote, whose stack has the browser's start environment only (40 KB more gave 639 frames).
    own = next((f for f in out if f.startswith("--js-flags=--stack-size=")), "")
    if sys.platform == "darwin" and (own == f"--js-flags=--stack-size={V8_STACK_KB}" or "--lds-arm64-frames" in own):
        used = len(json.dumps(moved).encode()) + 32 * len(moved)
        used += sum(len(f) + 1 for f in out if f.startswith("--lds-"))
        kb, _, rest = own.removeprefix("--js-flags=--stack-size=").partition(" ")
        out[out.index(own)] = f"--js-flags=--stack-size={int(kb) + -(-used // 1024)}{' ' * bool(rest)}{rest}"
    return out, moved


def cpu_performance(env: BrowserEnvironmentConfig) -> int | None:
    """navigator.cpuPerformance's class the profile shows: its own, else the one Chrome gives its reported thread
    count (chrome_ranges.cpu_performance_tier); None: the host's, unchanged (no thread count of its own either)."""
    hc = env.hardware_concurrency
    if env.cpu_performance or not hc:
        return env.cpu_performance
    os_name = gpu.profile_os(env)  # none declared: this machine's own, as raster_arch's (an Apple-silicon Mac's)
    return chrome_ranges.cpu_performance_tier(hc, os_name, chrome_ranges.arm_cpu(os_name, _architecture(env)))


def minimum_logical_font_size(env: BrowserEnvironmentConfig) -> int | None:
    """Chrome's localized web preference in the profile's UI language."""
    platform = chrome_ranges.target_os(env)
    if platform == "android":
        return 6  # WebPreferences default, no desktop font preference registered
    if platform not in ("macos", "windows"):
        return None
    ui = exit_locale.chrome_locale(env.locale or env.languages[0], platform)
    # locale_settings_{mac,win}.grd and platform_locale_settings/*.xtb.
    if ui in {"zh-CN", "zh-TW"}:
        return 12
    if ui in {"ar", "fa", "ja", "ko", "th"}:
        return 10
    return 9 if platform == "macos" and ui == "en-US" else 6


def profile_prefs(env: BrowserEnvironmentConfig, third_party_cookies: str) -> dict[str, Any]:
    """Chromium profile preferences merged into Default/Preferences before launch.

    The WebRTC policy is a pref (the switch --force-webrtc-ip-handling-policy is gone in recent builds); "off" also
    sets the most restrictive policy, which is all a build without patch 0009 applies. "auto" is resolved by the launch
    (BrowserRuntimeManager._build_spec); unresolved it is the most restrictive too.
    Third-party cookies: profile.cookie_controls_mode 1 = block, 2 = Chromium's default (allowed outside incognito).
    Blocking also arms Chromium's bounce tracking
    mitigation (feature DIPS, on by default), which records bounces only while third-party cookies are blocked.
    """
    policy = "disable_non_proxied_udp" if env.webrtc_policy in {"off", "auto"} else env.webrtc_policy
    prefs: dict[str, Any] = {"webrtc": {"ip_handling_policy": policy}}
    # the languages as Chrome's settings keep them (navigator.languages, Accept-Language): with --accept-lang (a build
    # without patch 0094) that switch wins over them; patch 0094 moves both mid-session
    langs = ",".join(env.languages)
    prefs["intl"] = {"selected_languages": langs, "accept_languages": langs}
    prefs["profile"] = {"cookie_controls_mode": 1 if third_party_cookies == "block" else 2}
    if env.do_not_track is not None:
        prefs["enable_do_not_track"] = env.do_not_track
    # the device's PDF viewer, else Chrome on Android's none; None removes it when the profile stops being one
    android = chrome_ranges.target_os(env) == "android"
    external = (not env.pdf_viewer) if env.pdf_viewer is not None else (True if android else None)
    prefs["plugins"] = {"always_open_pdf_externally": external}
    # the stock default spellcheck language (the deprecated single-dictionary pref, which Chromium moves into
    # spellcheck.dictionaries at start) makes a new profile download a Hunspell dictionary from redirector.gvt1.com;
    # "" leaves the list as the user sets it, and a language turned on in the settings downloads its dictionary then
    prefs["spellcheck"] = {"dictionary": "" if env.disable_background_networking else None}
    # Chrome's generic families on the identity's OS: e.g. serif is Times on macOS. LDS owns them: a profile of
    # another OS starts without any (the build's own, Linux's, which Android shares)
    table = generic_fonts(env)
    fonts: dict[str, dict[str, str | None]] | None = None
    if table:
        fonts = {}
        static = {k for t in exit_locale.font_defaults().values() for loc in t.values() for k in loc}
        # every kind for every script: generic_fonts gives a kind a key per script where Common's family is missing
        # (cursive.Jpan), which a later start (another locale, another set) must empty too (a stale cursive.Jpan
        # draws a ja page's cursive in Hiragino)
        kinds, scripts = {k.split(".")[0] for k in static}, {k.split(".")[1] for k in static}
        keys = {f"{kind}.{script}" for kind in kinds for script in scripts} | set(table)
        for key in sorted(keys):  # one the identity's Chrome has none for: "" (Blink drops it, not the build's own)
            kind, script = key.split(".")
            fonts.setdefault(kind, {})[script] = table.get(key, "")
    # Protected content: Chrome 158's "Don't allow sites to use content protection services" unless
    # the profile allows it; requestMediaKeySystemAccess then rejects every key system but Clear Key, no CDM reached
    prefs["webkit"] = {"webprefs": {"fonts": fonts, "encrypted_media_enabled": bool(env.enable_widevine)}}
    prefs["webkit"]["webprefs"]["minimum_logical_font_size"] = minimum_logical_font_size(env)
    # Chrome's own override of navigator.cpuPerformance (chrome_content_browser_client.cc, read for every
    # renderer at its start); None removes it, the host's class comes back
    prefs["cpu_performance_tier_override"] = cpu_performance(env)
    return prefs


def process_env(env: BrowserEnvironmentConfig) -> dict[str, str]:
    out = {}
    if env.timezone:
        out["TZ"] = env.timezone  # real ICU/libc timezone of the browser process (NATIVE on Linux/macOS)
    # The UI language (Chrome's application locale: its "Default" audio device, form validation messages): Chrome on
    # Linux reads LANGUAGE, not --lang (which Windows reads); without it a page sees English ones under any language
    lang = env.locale or env.languages[0]
    out["LANGUAGE"] = f"{lang.replace('-', '_')}:{lang.split('-')[0]}"
    return out


FONT_MANIFEST = "fonts-manifest.json"  # in the profile's directory: the faces its last launch pinned
Face = tuple[str, str, str | None]  # family, PostScript name, the font library's file (None: gone since the check)


def face_files(faces: list[FontFace], font_dir: Path | None, hashes: dict[str, str]) -> list[Face]:
    """Each face of the set with the font library file that holds it byte for byte now (`hashes`: SHA-256 -> file
    name), or None when that file is gone or changed since the Device Lab check: its family keeps only the others."""
    return [
        (f.family, f.postscript_name, str(font_dir / hashes[f.sha256]) if font_dir and f.sha256 in hashes else None)
        for f in faces
    ]


def _family_key(name: str) -> str:
    return "".join(name.split()).casefold()  # fontconfig compares family names ignoring case and blanks


GENERIC_FAMILIES = frozenset({"serif", "sans-serif", "sans", "monospace", "mono", "cursive", "fantasy", "system-ui",
                              "emoji", "math", "fangsong"})  # fmt: skip
HIDDEN_FAMILY = "LDS Hidden Family"  # no font has it: a request renamed to it finds no family of that name
# The names Skia on Linux accepts for whichever font of their class fontconfig ranks first, with no rule naming them
# (SkFontConfigInterface_direct.cpp GetFontEquivClass, IsMetricCompatibleReplacement): in a closed set "Cousine" found
# Liberation Mono when that sorted first. Hidden there unless the set has them (patch 0037 rejects the hidden name).
SKIA_METRIC_NAMES = (
    "Arial", "Arimo", "Liberation Sans", "Times New Roman", "Tinos", "Liberation Serif", "Courier New", "Cousine",
    "Liberation Mono", "Symbol", "Symbol Neu", "MS PGothic", "ＭＳ Ｐゴシック", "Noto Sans CJK JP", "IPAPGothic",
    "MotoyaG04Gothic", "MS Gothic", "ＭＳ ゴシック", "Noto Sans Mono CJK JP", "IPAGothic", "MotoyaG04GothicMono",
    "MS PMincho", "ＭＳ Ｐ明朝", "Noto Serif CJK JP", "IPAPMincho", "MotoyaG04Mincho", "MS Mincho", "ＭＳ 明朝",
    "IPAMincho", "MotoyaG04MinchoMono", "Simsun", "宋体", "Noto Serif CJK SC", "MSung GB18030", "Song ASC", "NSimsun",
    "新宋体", "N Song ASC", "Simhei", "黑体", "Noto Sans CJK SC", "MYingHeiGB18030", "MYingHeiB5HK", "PMingLiU",
    "新細明體", "Noto Serif CJK TC", "MSung B5HK", "MingLiU", "細明體", "PMingLiU_HKSCS", "新細明體_HKSCS",
    "MingLiU_HKSCS", "細明體_HKSCS", "Cambria", "Caladea", "Calibri", "Carlito",
)  # fmt: skip


def hidden_targets(
    families: Sequence[str], aliases: Mapping[str, str], fallback: Sequence[str] = (), others: Sequence[str] = ()
) -> list[str]:
    """The families fontconfig_hidden keeps out of reach under their own name: alias targets, `fallback` fonts and
    `others` the set neither names nor aliases, but no family of the set and no generic."""
    skip = {_family_key(f) for f in [*families, *GENERIC_FAMILIES]}
    keys = {_family_key(a) for a in aliases}
    others = [o for o in others if _family_key(o) not in keys]
    return [t for t in dict.fromkeys([*aliases.values(), *fallback, *others]) if _family_key(t) not in skip]


def fontconfig_hidden(
    families: Sequence[str], aliases: Mapping[str, str], fallback: Sequence[str] = (), others: Sequence[str] = ()
) -> str:
    """Rules that keep each font an alias resolves to (Liberation Sans for an iPhone's Arial) out of reach under its own
    name, unless the device has that family itself: a page asking for "Liberation Sans" on an iPhone profile finds no
    such font (WebKit and Skia accept a match only under the name the request has after fontconfig's rules), while
    "Arial" still renders with it. They precede the aliases, so only a request that names the target itself is renamed;
    generic families are left alone. `fallback` fonts (FontSet.fallback) are hidden alike, and `others` the set does
    not name (nor alias). Their full and PostScript names go at scan time (fontconfig_scan's `hidden`)."""
    targets = hidden_targets(families, aliases, fallback, others)
    return "".join(
        f'  <match target="pattern"><test qual="first" name="family" ignore-blanks="true"><string>{escape(t)}</string>'
        f'</test><edit name="family" mode="assign" binding="same"><string>{HIDDEN_FAMILY}</string></edit></match>\n'
        for t in targets
    )


# Patch 0197 asks fontconfig for each family under this program name before queryLocalFonts() gives it, and leaves out
# the ones the answer renames; every other lookup (CSS, local()) has another program name and finds them.
UNLISTED_RULE = (
    '  <match target="pattern"><test qual="first" name="prgname"><string>LDS font list</string></test>'
    '<test qual="first" name="family" ignore-blanks="true"><string>{name}</string></test>'
    '<edit name="family" mode="assign" binding="same"><string>{hidden}</string></edit></match>\n'
)


def unlisted_families(env: BrowserEnvironmentConfig) -> list[str]:
    """The families of the profile's set that queryLocalFonts() leaves out: the set's own (a device's list), else for a
    Mac identity a Mac's (font_presets.mac_unlisted)."""
    fonts = env.fonts
    if fonts is None or fonts.unlisted is not None:
        return list(fonts.unlisted or []) if fonts else []
    if font_platform(env) != "mac":
        return []
    from lds.services.font_presets import mac_unlisted  # not at the top: it imports the runtime

    major = str((env.client_hints.platform_version if env.client_hints else None) or "").split(".")[0]
    names = mac_unlisted(int(major) if major.isdigit() else None)
    return [f for f in fonts.families if f in names]


def fontconfig_select(families: list[str], faces: Sequence[Face] = ()) -> str:
    """<selectfont> of a per-profile fontconfig: every font rejected, then the `families` accepted (by pattern: a glob
    reject-all would also drop the font directories). A family with `faces` (face_files) is accepted face by face, by
    PostScript name and the library's file (not its other faces, nor a copy of this host, nor a face whose file is
    gone); the rest whole."""
    key = _family_key
    named = {key(f) for f in families}
    faces = [x for x in faces if key(x[0]) in named]
    pinned = {key(f) for f, _ps, _file in faces}
    accept = "".join(
        f'      <pattern><patelt name="family"><string>{escape(f)}</string></patelt></pattern>\n'
        for f in families
        if key(f) not in pinned
    ) + "".join(
        f'      <pattern><patelt name="postscriptname"><string>{escape(ps)}</string></patelt>'
        f'<patelt name="file"><string>{escape(file)}</string></patelt></pattern>\n'
        for _f, ps, file in faces
        if file
    )
    return (
        "  <selectfont>\n    <rejectfont>\n"
        '      <pattern><patelt name="scalable"><bool>true</bool></patelt></pattern>\n'
        '      <pattern><patelt name="scalable"><bool>false</bool></patelt></pattern>\n'
        f"    </rejectfont>\n    <acceptfont>\n{accept}    </acceptfont>\n  </selectfont>\n"
    )


def fontconfig_scan(names: Sequence[str], hidden: Sequence[str] = (), localized: str = "") -> str:
    """Scan rules of a closed set: a face keeps only the `names` it has (in their order), so its other family names
    (Avenir's "Avenir Medium", a legacy or localised one) are no family a page finds, as under CoreText and
    DirectWrite; a face named twice (Windows' "Segoe UI" and "Segoe UI Semibold") keeps both. They are collected in
    namelang, a pattern's element no face has (scan rules cannot edit one of their own), deleted before fontconfig
    caches the face. A face of a `hidden` family (hidden_targets: renamed in a request by fontconfig_hidden) loses its
    full and PostScript names: a lookup by them lists faces without the request rules (FcFontList; WebKit patch 0055's
    full-name match in a Safari session, Chrome's local()), and found "DejaVu Sans" and "Liberation Sans" in an
    iPhone's set where they only stand in for a fallback and Carlito. `localized`: rules after the set's own
    names (coretext_localized_rules: the names CoreText adds)."""
    keep = "namelang"
    has = f'<test name="{keep}" compare="not_eq"><string>{HIDDEN_FAMILY}</string></test>'
    collect = "".join(
        f'  <match target="scan"><test name="family" ignore-blanks="true"><string>{escape(f)}</string></test>'
        f'<edit name="{keep}" mode="append_last"><string>{escape(f)}</string></edit></match>\n'
        for f in names
    )
    put = "".join(
        f'  <match target="scan"><test name="{keep}"><string>{escape(f)}</string></test>'
        f'<edit name="family" mode="append_last"><string>{escape(f)}</string></edit></match>\n'
        for f in names
    )
    clear = '<edit name="family" mode="delete_all"/><edit name="familylang" mode="delete_all"/>'
    unnamed = "".join(
        f'  <match target="scan"><test name="family" ignore-blanks="true"><string>{escape(f)}</string></test>'
        '<edit name="fullname" mode="delete_all"/><edit name="fullnamelang" mode="delete_all"/>'
        '<edit name="postscriptname" mode="delete_all"/></match>\n'
        for f in hidden
    )
    return (
        f'{collect}  <match target="scan">{has}{clear}</match>\n{put}{localized}'
        f'  <match target="scan">{has}<edit name="{keep}" mode="delete_all"/></match>\n{unnamed}'
    )


# fontconfig's own 60-generic.conf rule, which a closed set has not (no rules of this host's configuration): emoji
# presentation asks for und-zsye, and a colour font then comes before a monochrome one, as Chrome draws emoji (on
# Windows Segoe UI Emoji, not Segoe UI Symbol, which also has U+1F600)
COLOR_EMOJI = (
    '  <match><test name="lang"><string>und-zsye</string></test>'
    '<test qual="all" name="color" compare="not_eq"><bool>true</bool></test>'
    '<test qual="all" name="color" compare="not_eq"><bool>false</bool></test>'
    '<edit name="color" mode="append"><bool>true</bool></edit></match>\n'
)
# CoreText and DirectWrite give a character the fallback of its script whatever the page's language (a Hebrew
# letter: Arial Hebrew); fontconfig's sort for it (gfx::GetFallbackFontForChar, FC_LANG the page's locale) puts first
# the fonts with that language's whole alphabet (for uk Arial, which also has Arabic's marks), so a probe of "שَ" saw
# two families fewer under a Ukrainian exit than under any other. A macOS or Windows device's set sorts it as for
# English; CJK (Han's glyphs differ by language) and the emoji request (und-zsye) keep theirs. qual="all": with "any"
# fontconfig honours only the first of several tests of one element.
_KEEP_LANG = "".join(
    f'<test qual="all" name="lang" compare="not_contains"><string>{t}</string></test>'
    for t in ("ja", "ko", "zh", "zsye")
)
SCRIPT_FALLBACK = (
    f'  <match target="pattern">{_KEEP_LANG}<edit name="lang" mode="assign" binding="same"><string>en</string></edit>'
    "</match>\n"
)
# The face a request without a family gets (Blink's last-resort font, FontCache::GetLastResortFallbackFont): stock
# shared and service workers have no generic font settings, so their font list ends there, not at the page's standard
# family. DirectWrite has no family "" nor "Sans", so Chrome on Windows takes Arial; on macOS it takes Times. A closed
# set has no 49-sansserif.conf, and the font service's empty family (or an absent one in-process) sorted to any face:
# in a worker an emoji font's monochrome U+1F603 came before the page's colour fallback (the lie probe).
LAST_RESORT_FAMILY = {"win": "Arial", "mac": "Times"}


def default_family_rule(family: str) -> str:
    """fontconfig: a pattern whose family is "" or absent (qual="all" matches an absent element) asks for `family`."""
    return (
        '  <match target="pattern"><test qual="all" name="family" compare="eq"><string></string></test>'
        f'<edit name="family" mode="append_last" binding="strong"><string>{escape(family)}</string></edit></match>\n'
    )


def local_alias_rules(aliases: Mapping[str, str], local: Sequence[str], hidden: Sequence[str]) -> str:
    """Give regular substitute faces the captured full names for local(). A hidden target has already lost
    its full and PostScript names. Put a visible alias first so the font service accepts the new full names
    (patch 0037), keeping the target behind it for CSS matching and its own name hidden from pages."""
    by_target: dict[str, list[str]] = {}
    for name in local:
        if name in aliases:
            by_target.setdefault(aliases[name], []).append(name)
    rules = []
    for target, names in by_target.items():
        full = "".join(f"<string>{escape(n)}</string>" for n in names)
        first = (
            f'<edit name="family" mode="prepend_first"><string>{escape(names[0])}</string></edit>'
            if target in hidden
            else ""
        )
        rules.append(
            f'  <match target="scan"><test name="family"><string>{escape(target)}</string></test>'
            '<test name="weight"><int>80</int></test><test name="slant"><int>0</int></test>'
            f'{first}<edit name="fullname" mode="append_last">{full}</edit></match>\n'
        )
    return "".join(rules)


def fontconfig_conf(
    families: list[str] | None,
    font_dir: Path | None,
    aliases: dict[str, str] | None = None,
    cache: Path | None = None,
    faces: Sequence[Face] = (),
    fallback: Sequence[str] = (),
    scan_rules: str = "",
    library_only: bool = False,
    script_fallback: bool = False,
    default_family: str | None = None,
    reject: Sequence[Path] = (),
    local_aliases: Sequence[str] = (),
    unlisted: Sequence[str] = (),
) -> str:
    """Per-profile fontconfig: only the given families (fontconfig_select; `faces` pin some to the device's files).
    `library_only` (a closed set, FontSet.library_only): the font library's directory alone, none of this host's.
    `aliases` map a family name the device resolves to an installed one (e.g. macOS's BlinkMacSystemFont to SF Pro)
    so a request for the alias renders as its target. With `cache` (the profile's cache directory) it is closed: this
    host's font directories without /etc/fonts' rules (no distribution alias such as Arial -> Liberation Sans) for
    every set but that of a profile keeping this Linux host's identity; else the system config first. Pass None for
    the inventory before choosing substitutes. `scan_rules` (a closed set's: windows_instance_rules) run before the
    set's own scan rules, so a family they add is one only where the set lists it (the inventory: every one).
    `script_fallback` (a closed set of a macOS or Windows device): a character's fallback by its script
    (SCRIPT_FALLBACK). `default_family` (a closed set's): the face a request without a family gets
    (LAST_RESORT_FAMILY). `reject`: the font library's files of another OS than the identity's
    (lds.devicelab.fonts.foreign_files), never loaded (reject_files). `unlisted`: families queryLocalFonts() leaves
    out (UNLISTED_RULE)."""
    # accept the families and the fonts aliases resolve to (else a substitution would be rejected and fall back), and
    # the hidden fallback fonts
    accept_names = list(dict.fromkeys([*(families or []), *(aliases or {}).values(), *fallback]))
    # <alias> ignores blanks, so a Windows profile with "Yu Gothic" also answered the Mac name "YuGothic".
    # Match the spelling as DirectWrite and CoreText do, keeping the target before the original name.
    alias = "".join(
        f'  <match target="pattern"><test name="family" ignore-blanks="false"><string>{escape(a)}</string></test>'
        f'<edit name="family" mode="prepend"><string>{escape(t)}</string></edit></match>\n'
        if script_fallback
        else f"  <alias><family>{escape(a)}</family><prefer><family>{escape(t)}</family></prefer></alias>\n"
        for a, t in (aliases or {}).items()
    )
    library = f"  <dir>{escape(str(font_dir))}</dir>\n" if font_dir else ""
    base = f"  <include>{escape(platform_fontconfig.system_conf())}</include>\n"
    others = SKIA_METRIC_NAMES if cache is not None else ()  # a closed set: no name of the host's metric classes
    scan = ""
    if cache is not None:
        # the set's faces only: `others` are not in it (fontconfig_select)
        hide = hidden_targets(families, aliases or {}, fallback) if families is not None else []
        scan = scan_rules + (fontconfig_scan(accept_names, hide) if families is not None else "")
        scan += local_alias_rules(aliases or {}, local_aliases, hide)
        if scan:  # the scan rules rename families in the cache: one per rule set
            cache = cache.with_name(f"{cache.name}-{hashlib.sha256(scan.encode()).hexdigest()[:16]}")
        base = (
            # this host's font directories and, on Windows, its packages' shared fonts (Cascadia Code)
            "".join(
                f"  <dir>{escape(d)}</dir>\n"
                for d in (() if library_only else (*SYSTEM_FONT_DIRS, *platform_fontconfig.package_font_dirs()))
            )
            + f"  <cachedir>{escape(str(cache))}</cachedir>\n{scan}{COLOR_EMOJI}"
            + (SCRIPT_FALLBACK if script_fallback else "")
            + (default_family_rule(default_family) if default_family else "")
        )
    selection = fontconfig_select(accept_names, faces) if families is not None else ""
    hidden = fontconfig_hidden(families, aliases or {}, fallback, others) if families is not None else ""
    hidden += "".join(UNLISTED_RULE.format(name=escape(f), hidden=HIDDEN_FAMILY) for f in unlisted)
    return (
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n<fontconfig>\n'
        f"{base}{library}{reject_files(reject)}{hidden}{alias}{selection}</fontconfig>\n"
    )


def reject_files(files: Sequence[PurePath]) -> str:
    """fontconfig rules that never load these files. A glob is a file name to fontconfig: it becomes its canonical
    absolute form, a relative one under the working directory, and matches a font's file name case-sensitively. Linux
    and macOS: the absolute path; fontconfig has no escape for "*" and "?", so each becomes "?" (any one character, that
    one too). Windows: an absolute glob becomes C:/d/fonts/x.ttf, which matches neither Windows library's own spelling
    of the file (the build's lds_fontconfig.dll: C:\\d\\fonts\\x.ttf; the WebKit prefix's GStreamer one:
    C:/d/fonts\\x.ttf), so there "*" then the path without its root, "?" for each separator."""

    def glob(f: PurePath) -> str:
        if isinstance(f, PureWindowsPath):
            return "*?" + re.sub(r"[\\/]", "?", str(f.relative_to(f.anchor)))
        return re.sub(r"[*?]", "?", str(f))

    globs = "".join(f"<glob>{escape(glob(f))}</glob>" for f in files)
    return f"  <selectfont><rejectfont>{globs}</rejectfont></selectfont>\n" if globs else ""


SYSTEM_FONT_DIRS = platform_fontconfig.SYSTEM_FONT_DIRS  # a closed fontconfig's directories of this host

# DirectWrite's weight, width and slope names (its WWS family model): a variable font's named instance whose name has
# other words is a family of its own on Windows (SitkaVF's "Small Bold" is "Sitka Small", SegUIVar's "Bold Display"
# "Segoe UI Variable Display"), which Chrome there finds by that name; fontconfig names it by the font's family only
WWS_WORDS = frozenset(w.casefold() for w in (
    "Thin", "Hairline", "ExtraLight", "UltraLight", "Light", "SemiLight", "DemiLight", "Regular", "Normal", "Book",
    "Medium", "SemiBold", "DemiBold", "Bold", "ExtraBold", "UltraBold", "Black", "Heavy", "ExtraBlack", "UltraBlack",
    "UltraCondensed", "ExtraCondensed", "Condensed", "SemiCondensed", "SemiExpanded", "Expanded", "ExtraExpanded",
    "UltraExpanded", "Italic", "Oblique",
))  # fmt: skip
INSTANCE_FORMAT = "%{file}|%{family}|%{style}|%{namedinstance}\n"  # fc-list's lines for windows_instance_rules


def windows_instances(fc_list: str) -> list[tuple[str, str, str]]:
    """(file, style, family) of each named instance of this Windows host's variable fonts whose DirectWrite family
    (WWS_WORDS) fontconfig's families lack; `fc_list`: fc-list's INSTANCE_FORMAT lines. Also a static face whose
    family ends in weight or width words where no face has the family without them: DirectWrite's WWS family of
    "Franklin Gothic Medium" is "Franklin Gothic", which Chrome on Windows finds."""
    rows = [[*line.split("|"), "", "", ""][:4] for line in fc_list.splitlines()]
    known = {f.casefold() for _file, families, _style, _named in rows for f in families.split(",") if f}
    out = []
    for file, families, styles, named in rows:
        if not families or not styles:
            continue
        fams, style = families.split(","), styles.split(",")[-1]  # an instance's own name is its last style
        if named == "True":
            name = " ".join([fams[0], *(w for w in style.split() if w.casefold() not in WWS_WORDS)])
            if name.casefold() not in {f.casefold() for f in fams}:
                out.append((file, style, name))
            continue
        words = fams[0].split()
        while len(words) > 1 and words[-1].casefold() in WWS_WORDS:
            words.pop()
        if (name := " ".join(words)).casefold() not in known:
            out.append((file, style, name))
    return out


def windows_typographic_families(fc_list: str) -> list[tuple[str, str]]:
    """(file, family) of this Windows host's variable fonts whose typographic family (fontconfig's first) is no
    DirectWrite family: every named instance adds an optical size word to it ("Sitka" of Sitka Text and Sitka Small,
    "Segoe UI Variable" of its Display, Text and Small), which Chrome on Windows 11 never finds; Bahnschrift's
    instances add weight and width words only, so "Bahnschrift" is one."""
    named: dict[tuple[str, str], set[str]] = {}
    for line in fc_list.splitlines():
        file, families, styles, flag = [*line.split("|"), "", "", ""][:4]
        if flag == "True" and families and styles:
            first = families.split(",")[0]
            words = [w for w in styles.split(",")[-1].split() if w.casefold() not in WWS_WORDS]
            named.setdefault((file, first), set()).add(" ".join([first, *words]).casefold())
    return [(file, first) for (file, first), names in named.items() if first.casefold() not in names]


def windows_default_families(fc_list: str) -> dict[str, tuple[str, bool]]:
    """file -> (the DirectWrite family of its default instance, whether its own faces already have it) for each of
    windows_typographic_families: fontconfig lists no named instance at the default's coordinates (the font's own
    default and variable faces stand for it), so the optical size of the one regular instance missing names it
    ("Segoe UI Variable Text"; Sitka's "Sitka Text", which its name table gives too). None where that is not one."""
    drop = dict(windows_typographic_families(fc_list))
    sizes: dict[str, dict[str, set[frozenset[str]]]] = {}
    own: dict[str, set[str]] = {}
    default: dict[str, frozenset[str]] = {}  # the default face's weight, width and slope ("Italic" in SitkaVF-Italic)

    def split(styles: str) -> tuple[str, frozenset[str]]:
        words = styles.split(",")[-1].split()
        wws = frozenset(w.casefold() for w in words if w.casefold() in WWS_WORDS) - {"regular", "normal", "book"}
        return " ".join(w for w in words if w.casefold() not in WWS_WORDS), wws

    for line in fc_list.splitlines():
        file, families, styles, flag = [*line.split("|"), "", "", ""][:4]
        if file not in drop:
            continue
        if flag != "True":
            own.setdefault(file, set()).update(f.casefold() for f in families.split(","))
            if styles:  # the default face (the variable face has no style)
                default[file] = split(styles)[1]
            continue
        size, wws = split(styles)
        sizes.setdefault(file, {}).setdefault(size, set()).add(wws)
    out = {}
    for file, by_size in sizes.items():
        base = default.get(file, frozenset())
        if len(missing := [s for s, ws in by_size.items() if base not in ws]) == 1:
            name = f"{drop[file]} {missing[0]}"
            out[file] = (name, name.casefold() in own.get(file, set()))
    return out


def windows_instance_rules(fc_list: str) -> str:
    """fontconfig scan rules that give each of windows_instances the family DirectWrite gives it and take from a
    variable font the typographic family DirectWrite does not have (windows_typographic_families), and the full name
    fontconfig gives its faces from it ("Segoe UI Variable": local() found it, Chrome on Windows 11 does not).
    The font's own default and variable faces get its default instance's family instead (windows_default_families),
    never none: a face without a family scores as well as any for every family a page asks for, so fontconfig matched
    Segoe UI Variable's to "Comic Sans MS" and 53 more families a page probes on a Windows host, which Chrome then
    took for missing (an inconsistent font set); where that family is not one the two keep the typographic one."""
    defaults = windows_default_families(fc_list)
    rules = []
    for file, family in windows_typographic_families(fc_list):
        for key in ("family", "fullname"):
            test = (f'  <match target="scan"><test name="file"><string>{escape(file)}</string></test>'
                    f'<test name="{key}"><string>{escape(family)}</string></test>')  # fmt: skip
            rules.append(f'{test}<test name="namedinstance"><bool>true</bool></test><edit name="{key}" mode="delete"/>'
                         "</match>\n")  # fmt: skip
            if file in defaults:
                name, has = defaults[file]
                edit = 'mode="delete"/>' if has else f'mode="assign"><string>{escape(name)}</string></edit>'
                rules.append(f'{test}<test name="namedinstance"><bool>false</bool></test><edit name="{key}" {edit}'
                             "</match>\n")  # fmt: skip
    return "".join(dict.fromkeys([
        *(f'  <match target="scan"><test name="file"><string>{escape(file)}</string></test>'
          f'<test name="style"><string>{escape(style)}</string></test>'
          f'<edit name="family" mode="append_last"><string>{escape(name)}</string></edit></match>\n'
          for file, style, name in windows_instances(fc_list)),
        *rules,
    ]))  # fmt: skip


@functools.cache
def coretext_names() -> dict[str, Any]:
    """coretext_names.json: a Mac's faces' CoreText names fontconfig lacks, and its stock families
    the capture page's probe never tries."""
    return dict(json.loads(Path(__file__).with_name("coretext_names.json").read_text(encoding="utf-8")))


def coretext_name_rules() -> str:
    """fontconfig scan rules that give each face of a Mac's the full and PostScript names CoreText gives it, which
    Chrome on a Mac matches local() by ("STIX Two Text Regular" and "SignPainter-HouseScript Semibold" load
    on a MacBook)."""
    return "".join(
        f'  <match target="scan"><test name="postscriptname"><string>{escape(ps)}</string></test>'
        + "".join(
            f'<edit name="{key}" mode="append_last"><string>{escape(n)}</string></edit>'
            for key, values in added.items()
            for n in values
        )
        + "</match>\n"
        for ps, added in coretext_names()["names"].items()
    )


def coretext_localized_rules() -> str:
    """fontconfig scan rules (after a closed set's own: fontconfig_scan's `localized`) that give each face of a
    Mac's the names Safari finds it by on macOS 27.2: the
    localized family names CoreText indexes (Al Bayan's "البيان", Geeza Pro's "جيزة"; not its Persian and Hindi
    ones), only the full names it indexes where fontconfig lists more ("Arial Negrita" no), and CoreText's own full
    and PostScript names (coretext_names' "names"). A Safari session on Linux then resolves 160 of 160 localized
    family names of a Mac's library and 1512 of its 1516 full names as Safari (before: 94, 898)."""
    data = coretext_names()
    own, families, fullnames = data["names"], data.get("families", {}), data.get("fullnames", {})
    out = []
    for ps in sorted({*own, *families, *fullnames}):
        edits = "".join(
            f'<edit name="family" mode="append_last"><string>{escape(n)}</string></edit>' for n in families.get(ps, [])
        )
        added = own.get(ps, {})
        if ps in fullnames:
            edits += '<edit name="fullname" mode="delete_all"/><edit name="fullnamelang" mode="delete_all"/>'
        for n in dict.fromkeys([*fullnames.get(ps, []), *added.get("fullname", [])]):
            edits += f'<edit name="fullname" mode="append_last"><string>{escape(n)}</string></edit>'
        for n in added.get("postscriptname", []):
            edits += f'<edit name="postscriptname" mode="append_last"><string>{escape(n)}</string></edit>'
        test = f'<test name="postscriptname"><string>{escape(ps)}</string></test>'
        out.append(f'  <match target="scan">{test}{edits}</match>\n')
    return "".join(out)


def windows_host_fontconfig(system_conf: Path, cache_root: Path, rules: str, dirs: Sequence[str] = ()) -> str:
    """The build's own Windows configuration (this host's fonts, fontconfig's default rules) with windows_instance_rules
    and a cache of their own: fontconfig keeps scan results in its cache and never checks them against the rules.
    `dirs`: more font directories (the packages' shared fonts, lds.platform.fontconfig.package_font_dirs)."""
    conf_d = escape(str(system_conf.parent / "conf.d"))  # its include is relative to its own directory
    text = system_conf.read_text(encoding="utf-8").replace(">conf.d</include>", f">{conf_d}</include>")
    cache = cache_root.with_name(f"{cache_root.name}-{hashlib.sha256(rules.encode()).hexdigest()[:16]}")
    text = "\n".join(x for x in text.splitlines() if "<cachedir" not in x)
    more = "".join(f"  <dir>{escape(d)}</dir>\n" for d in dirs)
    return text.replace("</fontconfig>", f"{more}  <cachedir>{escape(str(cache))}</cachedir>\n{rules}</fontconfig>")


def headless_screen_flag(env: BrowserEnvironmentConfig) -> list[str]:
    """New headless mode takes its virtual screen from --screen-info (Chromium 131+): Linux's (Ozone) in DIPs; Windows'
    is a monitor in physical pixels at its devicePixelRatio, which --force-device-scale-factor divides once more (a
    1470x956 screen at 2x became 367x239 DIPs and squeezed a page's popup), so there it carries the profile's scale
    and the launch drops that switch (forced_scale_in_headless). macOS' is in physical pixels too, but its
    devicePixelRatio is 1 or 2 only (2.625 came out 2): there the pixels go without it and --force-device-scale-factor
    stays, which divides them back to the profile's DIPs (rounded down: 1082 / 2.625 came out 413)."""
    if not env.screen:
        return []
    d = env.device_scale_factor
    if forced_scale_in_headless(env):
        w, h = round(env.screen.width * d), round(env.screen.height * d)
        return [f"--screen-info={{{w}x{h} devicePixelRatio={d:g}}}"]
    if sys.platform == "darwin" and d and d != 1:
        return [f"--screen-info={{{int(env.screen.width * d)}x{int(env.screen.height * d)}}}"]
    return [f"--screen-info={{{env.screen.width}x{env.screen.height}}}"]


def forced_scale_in_headless(env: BrowserEnvironmentConfig) -> bool:
    """Whether a headless launch here takes the profile's scale from --screen-info, not --force-device-scale-factor
    (Windows; headless_screen_flag)."""
    return sys.platform == "win32" and bool(env.screen and env.device_scale_factor and env.device_scale_factor != 1)
