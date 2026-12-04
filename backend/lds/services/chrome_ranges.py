"""Values a real Chrome can report, by browser version and the OS the profile presents.

Taken from Chromium's own code; a profile value outside these sets is something no real Chrome sends,
so the validator rejects it (error), and flags values that exist but are rare (warning).
"""

from __future__ import annotations

import re
from typing import Any

from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services import chrome_releases

OS_NAMES = ("windows", "macos", "linux", "chromeos", "android", "ios")

# third_party/blink/common/device_memory/approximated_device_memory.cc: the RAM rounded to a power of two
# and clamped. Chrome 147 changed the limits (chromestatus 6330376953921536): desktop [2, 32], Android [1, 8];
# before: [0.25, 8] everywhere. Chrome on iOS is WebKit, which has no navigator.deviceMemory.
DEVICE_MEMORY_SINCE_147 = {"android": (1.0, 2.0, 4.0, 8.0), "desktop": (2.0, 4.0, 8.0, 16.0, 32.0)}
DEVICE_MEMORY_BEFORE_147 = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0)

# ui/display/display.cc: 24 bits per pixel, or 30 on an HDR display (kDefault/kHDR10BitsPerPixel).
COLOR_DEPTHS = (24, 30)

# navigator_base.cc GetReducedNavigatorPlatform(): with the reduced User-Agent (all current Chrome
# versions) navigator.platform is one fixed string per OS - "Linux x86_64" even on ARM Linux.
NAVIGATOR_PLATFORMS = {
    "windows": ("Win32",),
    "macos": ("MacIntel",),
    "linux": ("Linux x86_64", "Linux armv81"),  # the second: Chrome on an Android tablet in desktop mode (its UA and
    # Client Hints say Linux x86_64, navigator.platform stays Android's: a Lenovo Yoga Tab Plus)
    "chromeos": ("Linux x86_64",),
    "android": ("Linux armv81", "Linux x86_64"),  # the second: Android tablets in desktop mode
    "ios": ("iPhone", "iPad"),
}
# Android WebView does not reduce it: the kernel's machine name (navigator_id.cc NavigatorID::platform()).
WEBVIEW_PLATFORMS = ("Linux aarch64", "Linux armv8l", "Linux armv7l", "Linux x86_64", "Linux i686")

# components/embedder_support/user_agent_utils.cc GetPlatformForUAMetadata() and the UA-CH spec.
CH_PLATFORMS = {
    "windows": "Windows",
    "macos": "macOS",
    "linux": "Linux",
    "chromeos": "Chrome OS",
    "android": "Android",
}
CH_ARCHITECTURES = ("x86", "arm", "")
CH_BITNESS = ("64", "32", "")
# user_agent_utils.cc GenerateBrandVersionList(): "Chromium", the embedder's own brand and one GREASE brand
# ("Not" + a greasey char + "A" + a greasey char + "Brand", GetGreasedUserAgentBrandVersion()). Embedder brands of
# the Chromium browsers LDS knows; any other is a brand LDS does not know (not proof of a modified browser).
CH_BRANDS = (
    "Chromium",
    "Google Chrome",
    "Microsoft Edge",
    "Microsoft Edge WebView2",
    "Brave",
    "Opera",
    "Opera GX",
    "Samsung Internet",
    "YaBrowser",
    "Yowser",
    "Android WebView",
    "Whale",
    "HeadlessChrome",
)
CH_GREASE_BRAND = re.compile(r"^Not[ ():\-./;=?_]A[ ():\-./;=?_]Brand$")
# Sec-CH-UA-Platform-Version (user_agent_utils.cc GetPlatformVersion): Linux sends ""; Windows the UniversalApiContract
# version "N.M.0" (1-10 Windows 10, 13 and up Windows 11; 19 is the highest Chromium 157 knows); macOS and Android the
# OS version "X.Y.Z". Oldest OS Chromium 157 runs on: Windows 10, macOS 13 (build/config/mac/mac_sdk.gni
# mac_min_system_version), Android 10 (build/config/android/config.gni default_min_sdk_version 29).
# shortcut: the newest majors are those known in 2026-11 (UniversalApiContract 19, macOS 27, Android 17): a newer
# Windows 11 contract (Chrome reads it from the registry) or OS release warns until it is added here.
PLATFORM_VERSION_MAJORS = {
    "windows": (*range(1, 11), *range(13, 20)),
    "macos": (13, 14, 15, 26, 27),  # macOS 15 was followed by 26 (2025)
    "android": tuple(range(10, 18)),
}
_PLATFORM_VERSION = re.compile(r"^(\d+)\.\d+\.\d+$")


def grease_brand(major: int) -> tuple[str, str]:
    """The GREASE brand and version Chrome `major` sends (GetGreasedUserAgentBrandVersion, seeded with the major):
    131 "Not_A Brand"/24, 157 "Not-A.Brand"/99. The full version list adds ".0.0.0"."""
    chars = " (:-./);=?_"
    return f"Not{chars[major % 11]}A{chars[(major + 1) % 11]}Brand", ("8", "99", "24")[major % 3]


def platform_version_issue(env: BrowserEnvironmentConfig, os_name: str) -> str | None:
    """What Chrome on `os_name` sends as the Client Hints platform version, when the profile's value is not that."""
    pv = env.client_hints.platform_version if env.client_hints else ""
    if os_name == "linux":
        return None if pv == "" else "an empty platform_version"
    majors = PLATFORM_VERSION_MAJORS.get(os_name)
    if majors is None:  # Chrome OS build numbers, iOS (no Client Hints): no range
        return None
    ua = re.search(r"Android (\d+); (?!K\b)", env.user_agent or "") if os_name == "android" else None
    if ua:  # an unreduced User-Agent (not "Android 10; K") names the real version
        majors = (int(ua[1]),)
    m = _PLATFORM_VERSION.match(pv)
    if m and int(m[1]) in majors and (os_name != "windows" or pv.endswith(".0")):
        return None
    if ua:
        return f"{majors[0]}.x.x (the User-Agent's Android {majors[0]})"
    if os_name == "windows":
        return "N.M.0 with N 1-10 on Windows 10 or 13-19 on Windows 11 (the UniversalApiContract version)"
    if os_name == "macos":
        return "13.x.x-15.x.x or 26.x.x-27.x.x (macOS 13 is the oldest Chrome supports)"
    return f"{majors[0]}.x.x-{majors[-1]}.x.x (Android {majors[0]} is the oldest Chrome supports)"


# Scale factors of real displays: Windows scaling presets, Retina, Android density buckets, iPhone.
TYPICAL_DPR = {
    "windows": (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0),
    "macos": (1.0, 2.0),
    "linux": (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0),
    "chromeos": (1.0, 1.25, 1.5, 1.6, 1.75, 2.0, 2.25, 2.5),
    "android": (0.75, 1.0, 1.5, 1.75, 2.0, 2.25, 2.5, 2.625, 2.75, 3.0, 3.5, 4.0),
    "ios": (2.0, 3.0),
}
# Touch screens report 10 points (Windows, Chrome OS, most Android) or 5 (iPhone, some Android).
TYPICAL_TOUCH_POINTS = {"ios": (5,), "android": (5, 10)}


def target_os(env: BrowserEnvironmentConfig) -> str | None:
    """The OS the profile presents, from Client Hints, then the User-Agent, then navigator.platform."""
    ch = env.client_hints
    if ch and ch.platform:
        for os_name, name in CH_PLATFORMS.items():
            if ch.platform == name:
                return os_name
        if ch.platform == "Chromium OS":
            return "chromeos"
    ua = env.user_agent or ""
    for token, os_name in (
        ("Android", "android"),
        ("iPhone", "ios"),
        ("iPad", "ios"),
        ("Windows NT", "windows"),
        ("Macintosh", "macos"),
        ("CrOS", "chromeos"),
        ("X11", "linux"),
        ("Linux", "linux"),
    ):
        if token in ua:
            return os_name
    p = env.platform or ""
    if p == "Win32":
        return "windows"
    if p == "MacIntel":
        return "macos"
    if p in {"iPhone", "iPad"}:
        return "ios"
    if p.startswith("Linux"):
        return "android" if env.mobile else "linux"
    return "android" if env.mobile else None


def ua_engine(ua: str) -> str | None:
    """The engine a User-Agent names: every iOS browser is WebKit, then Blink (Chrome/), WebKit (Safari/); None when
    it names neither."""
    if any(t in ua for t in ("iPhone", "iPad", "iPod")):
        return "webkit"
    for token, engine in (("Chrome/", "blink"), ("Safari/", "webkit")):
        if token in ua:
            return engine
    return None


def arm_cpu(os_name: str | None, architecture: str | None) -> bool:
    """The identity's CPU is ARM: Android, iOS, an "arm" architecture, and macOS without "x86" (Apple Silicon)."""
    return os_name in {"android", "ios"} or architecture == "arm" or (os_name == "macos" and architecture != "x86")


def cpu_performance_tiers(threads: int, os_name: str | None, arm: bool) -> tuple[int, ...]:
    """The navigator.cpuPerformance classes Chrome gives `threads` logical processors of any model on `os_name`
    (content/browser/cpu_performance/cpu_performance.cc GetTierFromCpuInfo): its model rules are AMD's and Intel's
    alone, but Apple M-series' 8-10 threads ultra; an ARM CPU (no model rule) is the thread count's class."""
    if threads <= 1 or (threads == 2 and arm):
        return (1,)
    if threads <= 4:
        if arm:
            return (2,)
        return (1, 2, 3) if threads == 4 else (1, 2)  # high: a 4-core Ryzen or Intel N-series
    if threads <= 10:
        # ultra: an Apple M-series of 8+, an Intel Core Ultra of 8+ (no Intel Mac has one)
        return (3, 4) if threads >= 8 and (arm if os_name == "macos" else not arm) else (3,)
    return (4,)


def cpu_performance_tier(threads: int, os_name: str | None, arm: bool) -> int:
    """The class Chrome gives `threads` of a CPU whose model LDS does not know: GetTierFromCpuInfo's rule for its
    thread count, an x86 CPU (Intel, AMD) of 2 threads mid, an ARM one low, an Apple Silicon Mac of 8 or more ultra.
    shortcut: the model rules of low-end Atoms, Celerons, 4-core Ryzens and Core Ultra are not ported; a capture of
    navigator.cpuPerformance gives those devices' class."""
    if threads <= 4:
        return 1 if threads == 1 or (threads == 2 and arm) else 2
    if threads <= 10:
        return 4 if os_name == "macos" and arm and threads >= 8 else 3
    return 4


def device_memory_values(major: int, os_name: str | None) -> tuple[float, ...]:
    if os_name == "ios":
        return ()
    if major >= 147:
        return DEVICE_MEMORY_SINCE_147["android" if os_name == "android" else "desktop"]
    return DEVICE_MEMORY_BEFORE_147


def ranges(env: BrowserEnvironmentConfig, major: int, host_os: str) -> dict[str, Any]:
    """Allowed values for the editor and the validator."""
    os_name = target_os(env) or host_os
    return {
        "os": os_name,
        "chrome_major": major,
        "device_memory": list(device_memory_values(major, os_name)),
        "color_depth": list(COLOR_DEPTHS),
        "hardware_concurrency": {"min": 1, "max": 256},
        "device_scale_factor": {"min": 0.5, "max": 5, "typical": list(TYPICAL_DPR.get(os_name, ()))},
        "max_touch_points": {"min": 1, "max": 16, "typical": list(TYPICAL_TOUCH_POINTS.get(os_name, (10,)))},
        "platform": list(
            WEBVIEW_PLATFORMS
            if os_name == "android" and "; wv)" in (env.user_agent or "")
            else NAVIGATOR_PLATFORMS.get(os_name, ())
        ),
        "client_hints": {
            "platform": CH_PLATFORMS.get(os_name),
            "architecture": list(CH_ARCHITECTURES),
            "bitness": list(CH_BITNESS),
        },
    }


def check(
    env: BrowserEnvironmentConfig,
    major: int,
    host_os: str,
    add: Any,
    *,
    snapshot: bool = False,
    full_version: str | None = None,
    threads: int | None = None,
) -> dict[str, Any]:
    """Validate `env` against what Chrome `major` reports on the profile's OS; add(level, code, message, field).
    `snapshot`: the values come from a Device Lab snapshot (a real device), so plausibility ranges are not applied.
    `full_version`: the full version the session's lists carry (the profile's, or the build's own).
    `threads`: the count the page sees without hardware_concurrency of the profile's (this host's, or cpu_cores')."""
    r = ranges(env, major, host_os)
    os_name = r["os"]
    shown = f"Chrome {major} on {os_name}"
    mem = env.device_memory
    if mem is not None and mem not in r["device_memory"]:
        allowed = ", ".join(f"{v:g}" for v in r["device_memory"]) or "none (no navigator.deviceMemory)"
        add(
            "error",
            "device_memory_impossible",
            f"{shown} reports device_memory {allowed}, not {mem:g}",
            "environment.device_memory",
        )
    if env.color_depth is not None and env.color_depth not in COLOR_DEPTHS:
        add(
            "error",
            "color_depth_impossible",
            f"Chrome reports color depth 24 (or 30 on HDR), not {env.color_depth}",
            "environment.color_depth",
        )
    hc = env.hardware_concurrency
    if hc is not None:
        if hc > 2 and hc % 2 and os_name != "macos":
            add(
                "warning",
                "hardware_concurrency_odd",
                f"{hc} threads: CPUs with SMT and phone SoCs report even counts",
                "environment.hardware_concurrency",
            )
        if os_name in {"android", "ios"} and hc > 12:
            add(
                "warning",
                "hardware_concurrency_mobile",
                f"{hc} threads is more than phones and tablets have",
                "environment.hardware_concurrency",
            )
    tier, seen = env.cpu_performance, hc or threads
    arm = arm_cpu(os_name, env.client_hints.architecture if env.client_hints else None)
    if tier is not None and seen is not None and tier not in (tiers := cpu_performance_tiers(seen, os_name, arm)):
        add(
            "error",
            "cpu_performance_impossible",
            f"Chrome on {seen} threads reports navigator.cpuPerformance {' or '.join(map(str, tiers))}, not {tier}: "
            "its class comes from the thread count and the CPU model",
            "environment.cpu_performance",
        )
    dpr = env.device_scale_factor
    typical = r["device_scale_factor"]["typical"]
    if dpr is not None and typical and dpr not in typical:
        add(
            "warning",
            "device_scale_factor_unusual",
            f"devicePixelRatio {dpr:g} is not a {os_name} display scale ({', '.join(f'{v:g}' for v in typical)})",
            "environment.device_scale_factor",
        )
    touch = env.touch if env.touch is not None else env.mobile
    if touch and env.max_touch_points not in r["max_touch_points"]["typical"]:
        add(
            "warning",
            "max_touch_points_unusual",
            f"touch screens on {os_name} report {' or '.join(map(str, r['max_touch_points']['typical']))} points",
            "environment.max_touch_points",
        )
    if env.platform is not None and r["platform"] and env.platform not in r["platform"]:
        add(
            "error",
            "platform_impossible",
            f"{shown} reports navigator.platform {' or '.join(r['platform'])}, not {env.platform!r}",
            "environment.platform",
        )
    ch = env.client_hints
    if ch is not None:
        if os_name == "ios":
            add(
                "warning",
                "client_hints_on_ios",
                "Chrome on iOS is WebKit and sends no Client Hints",
                "environment.client_hints",
            )
        elif r["client_hints"]["platform"] and ch.platform != r["client_hints"]["platform"]:
            add(
                "error",
                "ch_platform_impossible",
                f"Client Hints platform {ch.platform!r} does not match {os_name} ({r['client_hints']['platform']!r})",
                "environment.client_hints.platform",
            )
        if ch.architecture not in CH_ARCHITECTURES:
            add(
                "error",
                "ch_architecture_impossible",
                f"Client Hints architecture is 'x86', 'arm' or '', not {ch.architecture!r}",
                "environment.client_hints.architecture",
            )
        if ch.bitness not in CH_BITNESS:
            add(
                "error",
                "ch_bitness_impossible",
                f"Client Hints bitness is '64', '32' or '', not {ch.bitness!r}",
                "environment.client_hints.bitness",
            )
        names = [x.brand for x in (*(ch.brands or []), *(ch.full_version_list or []))]
        odd = sorted({n for n in names if n not in CH_BRANDS and not CH_GREASE_BRAND.match(n)})
        grease, version = grease_brand(major)
        if odd:
            add(
                "warning",
                "ch_brand_unknown",
                f"Client Hints brands {odd} are not brands LDS knows ({', '.join(CH_BRANDS)}, or one GREASE brand "
                f"such as {grease!r}): check the spelling; a brand no real browser sends marks a modified one",
                "environment.client_hints.brands",
            )
        wrong = sorted(
            {
                f"{b.brand}/{b.version}"
                for brands, want in ((ch.brands, version), (ch.full_version_list, f"{version}.0.0.0"))
                for b in brands or []
                if CH_GREASE_BRAND.match(b.brand) and (b.brand, b.version) != (grease, want)
            }
        )
        if wrong:
            add(
                "warning",
                "ch_grease_wrong_for_major",
                f"Chrome {major} sends the GREASE brand {grease!r} version {version}, not {', '.join(wrong)}: "
                "leave the brand lists out and the build sends its own (feature ch_build_grease)",
                "environment.client_hints.brands",
            )
        if names and "Chromium" not in names:
            add(
                "warning",
                "ch_brand_no_chromium",
                "every Chromium-based browser sends the 'Chromium' brand",
                "environment.client_hints.brands",
            )
        if not snapshot and (expected := platform_version_issue(env, os_name)):
            add(
                "warning",
                "ch_platform_version_implausible",
                f"{shown} sends Client Hints platform_version {expected}, not {ch.platform_version!r}",
                "environment.client_hints.platform_version",
            )
        key = chrome_releases.platform_key(ch.platform, ch.architecture, ch.bitness, env.user_agent or "")
        shipped = chrome_releases.released(major, key) if ch.full_version_list is None else None
        if ch.full_version and ch.full_version_list is None and not ch.full_version.startswith(f"{major}."):
            add(
                "error",
                "ch_full_version_major",
                f"client_hints.full_version {ch.full_version} is not a Chrome {major} release: the build's lists "
                "carry its own major, and it refuses another (patch 0060)",
                "environment.client_hints.full_version",
            )
        elif full_version and shipped and full_version not in shipped:
            add(
                "warning",
                "ch_full_version_unreleased",
                f"Google never shipped Chrome {full_version} on {key} (stable): pages that know the releases see a "
                f"browser that does not exist; Chrome {major} there was {', '.join(shipped)}",
                "environment.client_hints.full_version",
            )
        if ch.model and os_name != "android":
            add("warning", "ch_model_desktop", "only Android sends a device model", "environment.client_hints.model")
        if os_name == "android" and ch.mobile is False and "Mobile" in (env.user_agent or ""):
            add("warning", "ch_mobile_android", "a phone sends mobile=true", "environment.client_hints.mobile")
    return r
