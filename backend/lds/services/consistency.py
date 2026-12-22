"""ProfileConsistencyValidator: checks a profile's environment against the runtime that will run it."""

from __future__ import annotations

import math
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lds.network import tcpfp
from lds.platform import cpu_affinity
from lds.runtime.browser import emulation, gpu
from lds.runtime.browser.discovery import refusal
from lds.runtime.browser.emulation import (
    AUDIO_CPU,
    AUDIO_FEATURE,
    LIBM_CPU,
    LIBM_FEATURE,
    WIDEVINE,
    api_platform,
    audio_arch,
    build_brands,
    cpu_missing,
    default_nan,
    font_platform,
    gpu_canvas,
    libm,
    raster_arch,
    raster_cpu,
    raster_vendor,
    shader_precision,
)
from lds.schemas.environment import WEBGPU_LIMITS, BrowserEnvironmentConfig, resolve_for_build
from lds.schemas.network import SOCKS4_LOCAL_DNS
from lds.schemas.template import DeviceTemplateDoc
from lds.services import accuracy, chrome_ranges

NATIVE, EMULATED, UNSUPPORTED, UNAVAILABLE = "NATIVE", "EMULATED", "UNSUPPORTED", "UNAVAILABLE"
PATCHED = "NATIVE (LDS patch)"
PATCH_REPORTED = "EMULATED (LDS patch)"  # values the patched build reports; the hardware behind them is the host's
NOISE_UNSUPPORTED = (
    "profile noise needs an LDS Chromium build with the feature profile_noise; without it pages would see this "
    "machine's own canvas and audio output, so the profile does not start"
)
NOISE_HINT = "build or install the LDS Chromium (native/chromium), or set the noise mode to device"
READBACK_UNSUPPORTED = (
    "noise on getImageData needs an LDS build with it (Chromium: feature profile_noise_readback, patch 0059; "
    "WebKitGTK: patch 0048); without it pages would read this machine's exact pixels, so the profile does not start"
)
READBACK_HINT = "build or install the LDS browser build with it (native/), or turn off noise on getImageData"
# a pixel read-back test fills an 8x8 canvas with random colours, reads each pixel back
# (getImageData 1x1) and compares: the 2D pixel rule changes a pixel of such a canvas in about one load in ten, on every
# host (LDS builds 158.0.8127.88: Linux 102 of 1000, an arm64 Mac 93 of 1000; without the readback 0); a page can not
# tell a noised export from a device's without its own reference, but this read is one
READBACK_SEEN = (
    "a page's pixel test (an 8x8 canvas of random colours read back pixel by pixel) finds a changed pixel in about "
    "one page load in ten, on every host, and reports the pixel data as modified; without noise_readback it finds "
    "none, and a page's export round trip sees the noise instead"
)


def low_bits_note(features: Iterable[str]) -> str:
    """What masking the low bits of the profile noise gives a script (comparison 9e, LK6/LK7), by the build's rules."""
    if "profile_noise_v4" in features:
        return "no mask of low bits gives this machine's own values back (keyed pairs, profile_noise_v4)"
    return "a script that masks the low bits can recover this machine's own values (a build before profile_noise_v4)"


NOISE_REALTIME_UNSUPPORTED = (
    "noise on a realtime AudioContext's inputs (noise_surfaces audio_realtime) needs an LDS build with the feature "
    "noise_audio_realtime (Chromium patch 0086, WebKit 0077); an older one refuses the value, so the profile does "
    "not start"
)
IDENTITY_UNSUPPORTED = (
    "GPU identity masked or device needs an LDS Chromium build with the feature webgl_identity (patch 0006); without "
    "it pages would see this machine's GPU strings, so the profile does not start"
)
IDENTITY_HINT = "build or install the LDS Chromium (native/chromium), or set the GPU identity mode to host"
NO_BUCKET = (
    "GPU identity masked has no bucket for a {os} profile here: {why}. Its strings would be this {host} host's GPU's "
    "or none at all (no Chrome lacks WEBGL_debug_renderer_info), which no {os} device shows, so the profile does not "
    "start"
)
NO_BUCKET_HINT = (
    "set WebGL to swiftshader (the {os} software bucket, where gpu_buckets.json has one), GPU identity device with "
    "strings captured on a {os} device, or add a bucket from a capture of such a device"
)
WEBRTC_OFF_UNSUPPORTED = (
    "turning WebRTC off needs the LDS-patched Chromium with patch 0009 (feature webrtc_off); without it pages could "
    "still open WebRTC connections, so the profile does not start"
)
BATTERY_UNSUPPORTED = (
    "a fixed battery status needs the LDS-patched Chromium with patch 0009 (feature battery_fixed); without it pages "
    "would read this machine's battery, so the profile does not start"
)
STRIP_UNSUPPORTED = (
    "removing tracking parameters needs the LDS-patched Chromium with patch 0010 (feature strip_tracking_params); "
    "without it links keep their tracking parameters, so the profile does not start"
)
GEOLOCATION_UNSUPPORTED = (
    "fixed coordinates need the LDS-patched Chromium with patch 0013 (feature geolocation); without it a page with the "
    "geolocation permission would get this machine's own location, so the profile does not start"
)
WIDEVINE_UNSUPPORTED = (
    "Widevine requires a Chromium build with the widevine manifest feature (args.gn enable_widevine = true)"
)
STEALTH_UNSUPPORTED = (
    "automation stealth needs the LDS-patched Chromium with patch 0063 (feature automation_stealth); without it pages "
    "could see the automation client's traces, so the profile does not start"
)
# {why}: lds-build.json does not match its binary; running it without its features would be stock Chromium
BUILD_UNVERIFIED = (
    "{}: LDS does not trust this build's lds-build.json and does not run Chromium without its patches, so the profile "
    "does not start"
)
UNVERIFIED_HINT = "install a build made by native/chromium/build.sh: it writes the binary's SHA-256 into lds-build.json"
NO_BUILD = "no verified LDS Chromium build on this host: profiles run only on one (stock Chromium is not supported)"
NO_BUILD_HINT = "build and install one with native/chromium/build.sh (native/chromium/README.md), then refresh builds"
PORTABLE_RENDERING = (
    "portable rendering: Skia without this CPU's own code paths (--disable-skia-runtime-opts) and a software 2D canvas "
    "(--disable-accelerated-2d-canvas), so canvas output depends less on this machine's CPU and GPU; drawing is "
    "slower, most on canvas-heavy pages (stock Chromium switches)"
)
NO_DISPLAY = (
    "this session has no interactive desktop (a service or an SSH session) for a window to show on"
    if sys.platform == "win32"
    else "this process is outside the logged-in user's window server session (an SSH session or a daemon): no "
    "display for a window to show on"
    if sys.platform == "darwin"
    else "this machine has no display (DISPLAY/WAYLAND_DISPLAY) and no Xvfb for the profile (apt install xvfb)"
)
HEADLESS = (
    "headless Chromium says so: its User-Agent names HeadlessChrome (a build with patch 0080, feature headless_ua, "
    "sends a headed window's) unless the profile sets one, and its screen is 800x600 unless the profile sets one"
)
# start refused with this code (422): no build LDS runs, or a protection the user turned on that it cannot apply
FAIL_CLOSED = frozenset(
    {
        "no_browser",
        "noise_unsupported",
        "noise_readback_unsupported",
        "webgl_identity_unsupported",
        "webrtc_off_unsupported",
        "battery_unsupported",
        "strip_tracking_params_unsupported",
        "geolocation_unsupported",
        "widevine_unsupported",
        "automation_stealth_unsupported",
        "build_unverified",
    }
)
# Chromium-only settings an Android VM ignores: set (not the schema default) -> UNSUPPORTED with an info
ANDROID_ENV = ("block_trackers", "quic", "disable_background_networking", "block_sensors", "webgpu", "battery",
               "netinfo", "strip_tracking_params", "global_privacy_control", "do_not_track",
               "portable_rendering", "ip_family", "max_fps", "enable_widevine", "webgl_max_contexts", "media_hw",
               "gpu_throttling_rate", "shader_precision", "webgl_render", "webgpu_caps", "tls_min_version",
               "tls_trust_anchor_ids", "tcp_fingerprint", "reduce_accept_language", "blocked_permissions",
               "pdf_viewer")  # fmt: skip
ANDROID_STORAGE = {"third_party_cookies": "block", "ephemeral": True}  # the stored value that would change something
PROXY_MODE_KINDS = frozenset({"http", "https", "socks4", "socks4a", "socks5", "ssh"})
ENGINE_NAMES = {"webkit": "Safari/WebKit"}  # User-Agent engines Chromium is not
DEVICE_LAB_GROUP = "device-lab"  # the group of a Device Lab session's browser profile (values from a snapshot)
# What a Chromium profile shows whatever its User-Agent says (none of these exist, or differ, in Safari).
BLINK_SURFACES = (
    "navigator.getBattery (Battery Status), navigator.connection (Network Information), navigator.deviceMemory, "
    "Chromium's WebGL limits and extensions, the TLS and HTTP/2 fingerprint (BoringSSL) and V8's JavaScript behaviour"
)


X86_ON_ARM = (
    "this identity is an x86 computer (Windows, Linux or an Intel Mac) but this host is ARM (Apple Silicon): pages "
    "read ARM's NaN sign (the architecture byte: 127, not 255) and canvas and audio drawn on ARM's code paths. "
    "Run x86 identities on a Linux or Windows host; on this Mac run Mac, iPhone and Android identities"
)


def host_arm64() -> bool:
    import platform

    return platform.machine().lower() in ("arm64", "aarch64")


def host_os() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)


def host_timezone() -> str | None:
    """The zone a browser started without TZ gets: /etc/localtime's (the LDS server's own TZ is not passed on)."""
    try:
        target = str(Path("/etc/localtime").readlink())
    except OSError:
        target = ""
    if "zoneinfo/" in target:
        return target.split("zoneinfo/", 1)[1]
    try:
        return Path("/etc/timezone").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def host_has_global_ipv6() -> bool:
    """A global IPv6 address on this machine (Linux /proc/net/if_inet6, scope 00, not ULA): pages may load over IPv6."""
    try:
        lines = Path("/proc/net/if_inet6").read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    return any(len(f := ln.split()) >= 4 and f[3] == "00" and not f[0].startswith(("fc", "fd")) for ln in lines)


def is_utc(zone: str) -> bool:
    """UTC and its aliases (Etc/*, UCT, Zulu, GMT...): no consumer device reports them."""
    return zone.startswith("Etc/") or zone in {"UTC", "UCT", "GMT", "Zulu", "Universal", "Greenwich", "GMT0"}


@dataclass
class Report:
    issues: list[dict[str, str]] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)
    accuracy: dict[str, str] = field(default_factory=dict)  # param -> bit_exact/class/plausible (lds.services.accuracy)
    ranges: dict[str, Any] = field(default_factory=dict)  # values the build can report (chrome_ranges)

    def add(self, level: str, code: str, message: str, fld: str = "") -> None:
        self.issues.append({"level": level, "code": code, "field": fld, "message": message})

    @property
    def state(self) -> str:
        levels = {i["level"] for i in self.issues}
        return "invalid" if "error" in levels else "warning" if "warning" in levels else "valid"

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "issues": self.issues,
            "params": self.params,
            "accuracy": self.accuracy,
            "ranges": self.ranges,
        }


@dataclass
class Context:
    runtime: str
    isolation: str
    build_version: str | None
    build_patch: dict[str, Any] | None = None
    gpu_baseline: dict[str, Any] | None = None  # what WebGL the build showed on this machine (gpu.Baselines)
    template: DeviceTemplateDoc | None = None
    network_kind: str | None = None
    network_udp: bool = False  # SOCKS5 network with UDP ASSOCIATE
    # where the network's last check located its exit (network_location) and what UDP its proxy relayed ("udp")
    network_check: dict[str, Any] | None = None
    camera_backend: str | None = None
    os_isolation_available: bool = False
    tcp_fingerprint_available: bool = False  # lds-helper sets a namespace's SYN (its feature tcp_fingerprint)
    display_available: bool = True
    xvfb_available: bool = False  # no display: an LDS-managed Xvfb per run
    automation: bool = False  # automation.cdp_enabled: an automation channel, navigator.webdriver true
    automation_stealth: bool = False  # automation_stealth(): that channel in stealth mode (patch 0063)
    permissions: dict[str, str] = field(default_factory=dict)
    fake_microphone: bool = False
    microphone_file: str | None = None
    virtual_microphone: bool = False
    microphone_stream: bool = False  # the virtual microphone plays a stream (PulseAudio with 0066 alone; 0068: none)
    pulseaudio_available: bool = False
    blocklist_domains: int = 0  # domains of the imported tracker block lists (Settings → Network)
    storage: dict[str, Any] = field(default_factory=dict)  # the profile's storage settings (third_party_cookies, ...)
    host: str = field(default_factory=host_os)
    # looked up when built, through the module (tests pin them)
    host_timezone: str | None = field(default_factory=lambda: host_timezone())
    host_ipv6: bool = field(default_factory=lambda: host_has_global_ipv6())
    snapshot: bool = False  # a Device Lab session's profile: its values are a real device's (no plausibility ranges)
    cpu_cores: float | None = None  # resource_limits.cpu_cores: the logical CPUs the browser runs on (affinity)
    host_cpus: int = field(default_factory=lambda: len(cpu_affinity.host_cpus()))
    # the font families a profile of another OS's identity can show here (this host's and the font library's; the
    # manager reads them for a Windows or Mac identity on another host): core_fonts; None: not looked up
    font_families: frozenset[str] | None = None


def wav_issue(path: str) -> tuple[str, str] | None:
    """(level, message) when the fake microphone's file would not look like a real one (44.1/48 kHz, 16-bit).

    A missing file is a warning: an imported profile may point to a file that is copied later."""
    import wave

    try:
        with wave.open(path, "rb") as w:
            rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
    except FileNotFoundError:
        return "warning", f"{path} does not exist on this machine"
    except (OSError, wave.Error, EOFError):
        return "error", f"{path} is not a PCM WAV file"
    if rate not in (44100, 48000) or width != 2 or channels not in (1, 2):
        return "error", (
            f"{path}: {rate} Hz, {8 * width}-bit, {channels} channel(s); real microphones deliver 44100 or 48000 Hz, "
            "16-bit, mono or stereo"
        )
    return None


def _param_status(env: BrowserEnvironmentConfig, ctx: Context) -> dict[str, str]:
    patched = set((ctx.build_patch or {}).get("features", []))

    def st(name: str, default: str, how: str = PATCHED) -> str:
        return how if name in patched else default

    # Without the LDS patch feature a value has no mechanism (no DevTools fallback): UNSUPPORTED. CPU throttling too:
    # patch 0070 (cpu_throttling) slows a renderer's main thread and workers itself, DevTools is not used.
    tz_native = ctx.host in {"linux", "macos"}
    raster = (
        NATIVE
        if "raster" in env.host_classes
        else _cpu_status("raster_arch", raster_arch(env), raster_cpu(patched), patched)
    )
    out = {
        "timezone": st("timezone", NATIVE if tz_native else UNSUPPORTED),  # TZ of the browser process (Linux, macOS)
        "locale": st("locale", UNSUPPORTED),  # patch 0008 (--lds-locale)
        "languages": NATIVE,
        "user_agent": st("user_agent", NATIVE),  # Chromium's own --user-agent
        # a brand list left to the build needs ch_build_grease: an older patch 0001 would send no brands at all
        "client_hints": UNSUPPORTED
        if build_brands(env) and "ch_build_grease" not in patched
        else st("client_hints", UNSUPPORTED),
        "viewport": st("viewport", UNSUPPORTED),  # patch 0012 (--lds-viewport, --lds-mobile)
        "screen": st("screen", UNSUPPORTED),  # patch 0012 (--lds-screen)
        "device_scale_factor": NATIVE,  # --force-device-scale-factor
        "touch": NATIVE,  # --touch-events and --blink-settings (pointer/hover types, maxTouchPoints)
        # reported values only (EMULATED): the cores, memory and OS behind them stay this machine's
        "hardware_concurrency": st("hardware_concurrency", UNSUPPORTED, PATCH_REPORTED),
        "device_memory": st("device_memory", UNSUPPORTED, PATCH_REPORTED),
        "color_depth": st("color_depth", UNSUPPORTED),  # also CSS (color) and (monochrome): rendering follows it
        "platform": st("platform", UNSUPPORTED, PATCH_REPORTED),
        "vendor": st("vendor", UNSUPPORTED, PATCH_REPORTED),  # navigator.vendor: patch 0008 (no DevTools override)
        "color_scheme": st("color_scheme", UNSUPPORTED),  # patch 0013 (--lds-color-scheme)
        "reduced_motion": NATIVE,  # --force-prefers-reduced-motion / --force-prefers-no-reduced-motion
        "forced_colors": st("forced_colors", UNSUPPORTED),  # patch 0013 (--lds-forced-colors)
        "geolocation": st("geolocation", UNSUPPORTED),  # patch 0013 (--lds-geolocation)
        "permissions": NATIVE,  # Chromium content settings in Default/Preferences, written before launch
        # "off" hides RTCPeerConnection with patch 0009 only; the IP handling policy is a Chromium pref
        "webrtc_policy": st("webrtc_off", UNSUPPORTED) if env.webrtc_policy == "off" else NATIVE,
        "webgl": NATIVE,
        # Chromium feature WebGPUService; without a GPU SwiftShader's adapter (patch 0028, --lds-webgpu-software)
        "webgpu": PATCHED
        if env.webgpu != "disabled"
        and "webgpu_software" in patched
        and gpu.backend_for(env, ctx.gpu_baseline) == "swiftshader"
        else NATIVE,
        "battery": st("battery_fixed", UNSUPPORTED) if env.battery == "fixed" else NATIVE,
        "netinfo": NATIVE,  # --force-effective-connection-type
        "strip_tracking_params": st("strip_tracking_params", UNSUPPORTED) if env.strip_tracking_params else NATIVE,
        # GlobalPrivacyControlForce, present in Chromium 157 through 159 (Chromium plans to remove it once GPC ships)
        "global_privacy_control": NATIVE
        if (ctx.build_version or "").split(".")[0] in ("157", "158", "159")
        else UNSUPPORTED,
        "do_not_track": NATIVE,  # pref enable_do_not_track
        "reduce_accept_language": NATIVE,  # Chromium feature ReduceAcceptLanguage
        "pdf_viewer": NATIVE,  # Chrome's pref plugins.always_open_pdf_externally
        "blocked_permissions": NATIVE,  # Chromium content settings blocked (Default/Preferences)
        "cpu_performance": NATIVE,  # pref cpu_performance_tier_override (Chrome's own, navigator.cpuPerformance)
        # visibility (patch 0004) and focus (patch 0013); background throttling off with Chromium's switches
        "keep_active": PATCHED if {"keep_visible", "keep_focused"} <= patched else UNSUPPORTED,
        "webgl_caps": st("webgl_caps", UNSUPPORTED),
        "webgpu_caps": st("webgpu_caps", UNSUPPORTED),  # patch 0028 (--lds-webgpu-caps)
        "webgl_max_contexts": st("webgl_max_contexts", UNSUPPORTED),  # patch 0021 (--lds-webgl-max-contexts)
        # patch 0022 (--lds-media-hw): the answer only, decoding stays this build's software decoders
        "media_hw": st("media_hw", UNSUPPORTED, PATCH_REPORTED),
        "shader_precision": _precision_status(env, ctx, patched),
        "webgl_render": _render_status(env, ctx, patched),
        "webgl_identity": PATCH_REPORTED if "webgl_identity" in patched else UNSUPPORTED,
        "noise": st("profile_noise", UNSUPPORTED),
        # per-profile fontconfig: Linux's, and the build's own on Windows and macOS (win-0033, mac-0033: font_platform)
        "fonts": NATIVE if ctx.host == "linux" or "font_platform" in patched else UNSUPPORTED,
        # patch 0068: the engine's own silent output of the profile's format (any OS); else a PulseAudio sink (Linux)
        "audio_output": st(
            "audio_live", (NATIVE if ctx.pulseaudio_available else UNAVAILABLE) if ctx.host == "linux" else UNSUPPORTED
        ),
        "cpu_throttling_rate": st("cpu_throttling", UNSUPPORTED),
        # the runtime moves the GPU process into a cgroup of its own (lds.platform.linux.cgroup.gpu_cgroup)
        "gpu_throttling_rate": "NATIVE (OS cgroup cpu.max)" if ctx.host == "linux" else UNSUPPORTED,
        "third_party_cookies": NATIVE,  # profile setting: Chromium pref profile.cookie_controls_mode
        "ephemeral": NATIVE,  # profile setting: Chromium runs on an empty user-data dir, deleted at stop
        "quic": PATCHED if quic_relayed(env, ctx) else NATIVE,  # --disable-quic; through the relay patch 0018
        "tls_min_version": NATIVE,  # Chromium's --ssl-version-min
        "tls_trust_anchor_ids": NATIVE,  # Chromium's stock feature TLSTrustAnchorIDs (--disable-features)
        "portable_rendering": NATIVE,  # --disable-skia-runtime-opts, --disable-accelerated-2d-canvas
        # domain level, in the profile's LDS gateway: only proxy and SSH networks have one (proxy mode and OS isolation)
        "block_trackers": (NATIVE if ctx.blocklist_domains else UNAVAILABLE)
        if ctx.network_kind in PROXY_MODE_KINDS
        else UNSUPPORTED,
        "disable_background_networking": NATIVE,  # Chromium switches, features (QUIET_START) and a pref
        "block_sensors": NATIVE,  # Chromium's content setting "sensors" blocked (Default/Preferences)
        "ip_family": _ip_family_status(env, ctx, patched),
        "tcp_fingerprint": _tcp_plan(env, ctx)[0],  # the presented OS's SYN in the profile's namespace
        # patch 0049 (--lds-frame-rate) exactly; patch 0016 (--lds-max-fps) alone lowers only
        "max_fps": PATCHED if {"frame_rate", "max_fps"} & patched else UNSUPPORTED,
        # protected content blocked: Chrome's own pref, any build; allowed: the build's Widevine CDM (args.gn), its
        # component through --lds-widevine (patch 0030)
        "enable_widevine": NATIVE
        if not env.enable_widevine
        else PATCHED
        if patched >= WIDEVINE
        else NATIVE
        if "widevine" in patched
        else UNSUPPORTED,
        # every profile has the CPU raster code paths of its device class (patch 0031); this host must run them;
        # Device Lab's host class: this host's own (no switch)
        "raster_arch": raster,
        # a vendor's x86 reciprocal estimates (patch 0071; Intel's unless the profile names one) over the class's code
        # paths, where they run: a build without raster_arch, or a CPU without them (an arm64 Mac runs no x86-64 code
        # paths at all), draws with this host's code paths anyway (raster_arch_unsupported, raster_arch_unavailable)
        **({"raster_vendor": st("raster_vendor", UNSUPPORTED)} if raster_vendor(env) and raster == PATCHED else {}),
        "api_platform": _api_platform_status(env, ctx, patched),
        # what Web Share, contacts, Bluetooth, NFC and Digital Goods answer where Linux has no service (patch 0040)
        "api_answers": NATIVE if api_platform(env) is None else st("api_platform", UNSUPPORTED),
        **_screen_window_status(env, patched),
        **_device_surface_status(env, patched),
        **_platform_media_status(env, patched),
    }
    if env.noise_readback and env.noise == "profile":  # the opt-in only: off, getImageData is the engine's own
        out["noise_readback"] = st("profile_noise_readback", UNSUPPORTED)  # patch 0059 (--lds-farbling-readback)
    host = set(env.host_classes)  # Device Lab: classes left to this host, no switch (emulation.native_flags)
    if (lib := libm(env)) and "libm" not in host:  # the device OS's libm (patch 0032), CORE-MATH for Apple's (0056)
        out["libm"] = _cpu_status(LIBM_FEATURE[lib], lib, LIBM_CPU, patched)
    if font_platform(env) and env.font_render == "portable":  # the device OS's text parameters, rules (patch 0033)
        out["font_platform"] = PATCHED if "font_platform" in patched else UNSUPPORTED
    if env.font_render == "system":  # this host's native text stack: CoreText, DirectWrite; Linux's own fontconfig
        system = "font_render_system" in patched
        out["font_render"] = PATCHED if system else NATIVE if ctx.host == "linux" else UNSUPPORTED
    if env.noise == "profile" and env.noise_surfaces is not None:  # the noise on some surfaces only
        realtime = "audio_realtime" not in env.noise_surfaces or "noise_audio_realtime" in patched  # patch 0086
        out["noise_surfaces"] = st("noise_surfaces", UNSUPPORTED) if realtime else UNSUPPORTED
    if font_platform(env) == "android":  # fonts.xml's fallback: Skia's order (patch 0053), else fontconfig's rules
        out["font_fallback"] = PATCHED if "font_fallback" in patched else NATIVE
    if (aa := audio_arch(env)) and "audio" not in host:  # WebAudio's code paths of the device class (0034, 0056)
        out["audio_arch"] = _cpu_status(AUDIO_FEATURE.get(aa, "audio_arch"), aa, AUDIO_CPU, patched)
    # the default NaN of the device's CPU: x86's is this host's own, ARM's needs patch 0036
    out["default_nan"] = (
        NATIVE if default_nan(env) == "x86" or "nan" in host else PATCHED if "default_nan" in patched else UNSUPPORTED
    )
    return out


def _platform_media_status(env: BrowserEnvironmentConfig, patched: set[str]) -> dict[str, str]:
    """patch 0049: the device's (or its class's) codecs, media answers, display, system colors,
    wheel, barcode formats, WebXR modes, heap memory and ICU data; editing behaviour and overlay scrollbars are stock
    switches. A value left to the host (a Linux profile, nothing captured) is this build's own (NATIVE); system colors
    without a capture are HOST_OWN's NONE (Chromium's defaults, no platform's)."""

    def need(feature: str, applies: bool) -> str:
        return (PATCHED if feature in patched else UNSUPPORTED) if applies else NATIVE

    wheel = emulation.wheel_delta(env)
    data = emulation.icu_data(env)
    return {
        "codecs_deny": need("codecs_deny", bool(env.codecs_deny)),
        "media_containers": need("media_containers", bool(env.media_containers)),
        "media_caps": need("media_caps", emulation.media_caps(env) is not None),
        "display_color": need("display_color", emulation.display_color(env) is not None),
        "system_colors": need("system_colors", True) if emulation.system_colors(env) else HOST_OWN["system_colors"],
        # font: menu, status-bar... of Windows' text (patch 0033); another platform's are this build's own
        "system_fonts": need("system_fonts", emulation.system_fonts(env) is not None),
        # a Mac's notch is patch 0052's model (--lds-wheel=mac); a number of pixels patch 0049's
        "wheel_delta": need("wheel_mac" if wheel == "mac" else "wheel", wheel is not None),
        "barcode_formats": need("barcode_formats", emulation.barcode_formats(env) is not None),
        "xr_modes": need("webxr", emulation.xr_modes(env) is not None),
        "physical_memory": need("physical_memory", emulation.physical_memory(env) is not None),
        "icu_data": need(f"icu_{data}", data is not None),
        # an Android profile's window.chrome without chrome.app (patch 0049 with --lds-api-platform)
        "window_chrome": need("window_chrome", emulation.android(env)) if api_platform(env) else NATIVE,
        "editing": NATIVE,  # stock --blink-settings editingBehaviorType
        "scrollbars": NATIVE,  # stock --enable-features=OverlayScrollbar, or the build's own Fluent scrollbars
    }


# A surface the profile leaves to this host or build, with no class value: what the page sees is not the device's (or
# its class's), so no accuracy is stated (lds.services.accuracy.working); a Device Lab capture gives the device's.
HOST_OWN = {
    "speech_voices": (
        "NONE (no voices: the Linux build has none; a Windows or macOS host's own are hidden, they would name this "
        "machine)"
    ),
    "screen_avail": "NONE (this host's: the whole screen, no menu bar, Dock or taskbar)",
    "screen_label": "NONE (this host's screen label and isInternal)",
    "window": "NONE (the viewport's size where the X server puts it: outerHeight equals innerHeight)",
    "keyboard_layout": "NONE (this host's X keyboard layout)",
    "system_colors": "NONE (this build's own system colors)",
    "screen_single": "NONE (this host's monitors: screen.isExtended and getScreenDetails() follow them)",
}
NO_VOICES = HOST_OWN["speech_voices"]


def _device_surface_status(env: BrowserEnvironmentConfig, patched: set[str]) -> dict[str, str]:
    """patches 0044-0048: every profile gets the device's (or its class's) sensors, battery, link,
    voices, speech recognition outcome and WebAuthn answers; without the patch a page would see this machine's."""

    def st(feature: str, applies: bool = True) -> str:
        return (PATCHED if feature in patched else UNSUPPORTED) if applies else NATIVE

    return {
        "sensors": st("sensors"),
        # battery "fixed" is patch 0009's (the battery key); else the device's battery, never this machine's
        "battery_status": st("battery_status", env.battery != "fixed"),
        "connection": st("connection", emulation.connection(env) is not None),
        # a file camera (0065) carries its facing, and with 0067 the device's other cameras are listed too: Windows
        # and macOS builds have no 0046 (V4L2), and a Device Lab session showed only the first camera there
        "camera_facing": PATCHED
        if {"file_cameras", "camera_formats"} <= patched
        else st("camera_facing", env.mobile or bool(env.camera_facing)),
        "camera_formats": st("camera_formats", bool(env.camera_formats)),  # patch 0067: the device's camera modes
        "camera_photo": st("camera_photo", bool(env.camera_photo)),  # patch 0096: the device camera's ImageCapture
        "microphone_modes": st("audio_echo_modes"),  # patch 0098: the microphones' echo modes, the device's
        # only the profile's own cameras (patch 0050); without it every V4L2 camera of this host and other profiles
        "video_devices": st("video_devices"),
        # no list for the class (Android, macOS, Linux without a capture): this build's own, no voices
        "speech_voices": st("speech_voices") if emulation.speech_voices(env) is not None else NO_VOICES,
        "speech_recognition": st("speech_recognition"),
        "webauthn": st("webauthn_answers"),
    }


def _screen_window_status(env: BrowserEnvironmentConfig, patched: set[str]) -> dict[str, str]:
    """patches 0041-0043: a value the profile (or its class) has needs its patch feature; a
    value it leaves to the host (a desktop without a captured area, label, window or layout) is HOST_OWN's NONE."""

    def need(feature: str, applies: bool, own: str = NATIVE) -> str:
        return (PATCHED if feature in patched else UNSUPPORTED) if applies else own

    phone = env.mobile
    android = phone and emulation.android(env)
    avail = need("screen_avail", emulation.screen_avail(env) is not None, HOST_OWN["screen_avail"])
    label = need("screen_label", env.screen_label is not None or env.screen_internal, HOST_OWN["screen_label"])
    # stock --window-size / --window-position (a window manager of the host's own display may still move it); a
    # phone's window is its screen (patch 0041, mobile_window)
    window = need("mobile_window", True) if phone else NATIVE if emulation.desktop_window(env) else HOST_OWN["window"]
    return {
        "screen_avail": avail,
        "screen_label": label,
        "screen_internal": label,
        "window": window,
        "mobile_window": need("mobile_window", phone),
        "browser_controls": need("browser_controls", emulation.browser_controls(env) is not None),
        "viewport_pixels": need("viewport_pixels", phone and env.viewport_pixels is not None),  # patch 0130
        "virtual_keyboard": need("virtual_keyboard", emulation.virtual_keyboard(env) is not None),
        "orientation_lock": need("orientation_lock", android),
        "touch_input": need("touch_input", emulation.touch_input(env) is not None),
        "soft_keyboard": need("soft_keyboard", android),
        "keyboard_layout": need(
            "keyboard_layout", emulation.keyboard_layout(env) is not None, HOST_OWN["keyboard_layout"]
        ),
        # one screen whatever this host's monitors (patch 0041 with --lds-screen), or the device's several
        "screen_single": PATCHED if env.screen and "screen_single" in patched else HOST_OWN["screen_single"],
        "screens": need("screens", bool(env.screens)),
        "screen_rotation": need("screen_rotation", bool(env.screen_rotation)),
        # stock --blink-settings (primaryPointerType, availablePointerTypes, primaryHoverType, availableHoverTypes)
        **dict.fromkeys(("pointer", "hover", "any_pointer", "any_hover"), NATIVE),
    }


def _api_platform_status(env: BrowserEnvironmentConfig, ctx: Context, patched: set[str]) -> str:
    """The web API set of the presented OS: Linux's is the build's own; another needs the build's
    blink_features table (stock --enable/--disable-blink-features), its answers patch 0040; Chrome on iOS is WebKit."""
    from lds.services.chrome_ranges import target_os

    if target_os(env) == "ios":
        return UNSUPPORTED
    if api_platform(env) is None:
        return NATIVE
    if not isinstance((ctx.build_patch or {}).get("blink_features"), dict):
        return UNSUPPORTED
    return PATCHED if "api_platform" in patched else NATIVE


def _precision_status(env: BrowserEnvironmentConfig, ctx: Context, patched: set[str]) -> str:
    """mediump/lowp on SwiftShader: binary16 rounding emulates a mobile GPU (patch 0024); highp
    computes them as highp and reports them so (stock switch, patch 0024); a host GPU computes at its own precision."""
    precision = shader_precision(env)
    if precision is None or "webgl" in env.host_classes:
        return NATIVE
    if gpu.backend_for(env, ctx.gpu_baseline) != "swiftshader":
        return UNSUPPORTED
    feature = "swiftshader_fp16" if precision == "fp16" else "angle_precision_highp"
    return (PATCH_REPORTED if precision == "fp16" else PATCHED) if feature in patched else UNSUPPORTED


def _render_status(env: BrowserEnvironmentConfig, ctx: Context, patched: set[str]) -> str:
    """WebGL drawing on SwiftShader as a GPU: filtering weights and math by patch 0027, dithering by
    the stock emulateDithering; a host GPU draws its own way (NATIVE), a set value it cannot apply is UNSUPPORTED."""
    if gpu.backend_for(env, ctx.gpu_baseline) != "swiftshader":
        return UNSUPPORTED if env.webgl_render else NATIVE
    if "webgl" in env.host_classes:  # Device Lab: SwiftShader's own drawing (emulation.swiftshader_flags)
        return NATIVE
    return PATCHED if "swiftshader_render" in patched else UNSUPPORTED


def _cpu_status(feature: str, value: str, needs: dict[str, tuple[str, ...]], patched: set[str]) -> str:
    """PATCHED with the build's feature and this CPU's instructions for `value`; UNSUPPORTED or UNAVAILABLE."""
    if feature not in patched:
        return UNSUPPORTED
    return UNAVAILABLE if cpu_missing(value, needs) else PATCHED


def param_accuracy(
    env: BrowserEnvironmentConfig, params: dict[str, str], patched: set[str] | None = None
) -> dict[str, str]:
    """The accuracy of each device-surface parameter with a working mechanism (lds.services.accuracy); `patched`: the
    build's features."""
    mode = env.webgl_identity.mode if env.webgl_identity else None

    def key(k: str) -> str:  # a value the profile leaves to its class (emulation's defaults) is the class's
        if k not in CLASS_DEFAULTED or getattr(env, k) is not None:
            return k
        # no class value: this build's own (a status that names no working mechanism states no accuracy)
        return f"{k}_class" if getattr(emulation, k)(env) is not None else k

    out = {k: accuracy.of(key(k), m, identity=mode, noise=env.noise) for k, m in params.items()}
    from lds.services.chrome_ranges import ua_engine

    if out.get("raster_arch") and ua_engine(env.user_agent or "") == "webkit":
        out["raster_arch"] = "plausible"  # Safari draws with CoreGraphics, not Skia: arm64 Skia is only consistent
    if out.get("font_platform") and font_platform(env) in ("mac", "win"):
        out["font_platform"] = "plausible"  # their parameters and metric rules, not CoreText's or DirectWrite's raster
    if out.get("audio_arch") and not audio_class(env, patched or set()):
        out["audio_arch"] = "plausible"
    if out.get("wheel_delta") and emulation.wheel_delta(env) == "mac":
        out["wheel_delta"] = "plausible"  # macOS's tenth of a line exactly, its acceleration a model (patch 0052)
    if out.get("font_fallback") and params.get("font_fallback") == NATIVE:
        out["font_fallback"] = "plausible"  # fontconfig's rules after fonts.xml, not Skia's order (patch 0053)
    if out.get("codecs_deny") and "codecs_deny_decode" not in (patched or set()):
        out["codecs_deny"] = "plausible"  # the answers say no, a stream of a denied codec still plays (patch 0051)
    if out.get("barcode_formats") and "barcode_decoder" not in (patched or set()):
        out["barcode_formats"] = "plausible"  # the device's formats; detect() finds no barcode (no patch 0061)
    if out.get("window") and emulation.desktop_window(env) != env.window:
        out["window"] = "plausible"  # the page in its OS's browser frame (LD8, WINDOW_FRAME), not a captured window
    if out.get("libm") and libm(env) == "cr":
        out["libm"] = "plausible"  # a correctly rounded stand-in for Apple's libm, not its code
    if out.get("system_colors") and not env.system_colors:
        out["system_colors"] = "class"  # Chrome's palette on a Windows with its default colors, not captured ones
    if params.get("default_nan") == NATIVE:
        out["default_nan"] = "bit_exact"  # x86's NaN on this x86 host: every x86 device's own, for any input
    return {k: a for k, a in out.items() if a}


def audio_class(env: BrowserEnvironmentConfig, patched: set[str]) -> bool:
    """Whether the identity's WebAudio output is its device class's (patch 0034): Android's code paths with bionic's
    whole libm (patch 0035), or an x86 identity's own Linux code paths. A Mac's stays plausible: arm64-apple (patch
    0056) runs the Mac's Biquad, but vDSP's sums (Conv, Vsvesq, Zvmul) and Apple's libm are not reproduced and CORE-MATH
    only stands in for the latter; so does Windows': UCRT's log10f and powf are Microsoft's own."""
    from lds.services.chrome_ranges import target_os

    os_name = target_os(env)
    if os_name == "android":
        return libm(env) == "bionic" and "libm_bionic_math" in patched
    return os_name in (None, "linux", "chromeos") and audio_arch(env) != "arm64"  # None: the build's own Linux


# captured: the device's own; else its class's
CLASS_DEFAULTED = frozenset(
    {
        "speech_voices",
        "webauthn",
        "screen_avail",
        "keyboard_layout",
        "touch_input",
        "display_color",
        "scrollbars",
        "wheel_delta",
        "editing",
        "barcode_formats",
        "xr_modes",
        "physical_memory",
        "icu_data",
        "media_caps",
    }
)


WEBRTC_HIDES_ADDRESS = frozenset({"off", "disable_non_proxied_udp"})  # no STUN outside a proxy: no address to show


def ip_family(env: BrowserEnvironmentConfig, network_kind: str | None) -> str:
    """The profile's IP family, else LDS's: ipv4 where WebRTC can show an address (STUN) and the route is this
    machine's or a direct network, so HTTP and STUN leave through one IPv4 address; auto behind a proxy or a VPN."""
    if env.ip_family:
        return env.ip_family
    return "ipv4" if env.webrtc_policy not in WEBRTC_HIDES_ADDRESS and network_kind in {None, "direct"} else "auto"


def proxy_udp(ctx: Context) -> str | None:
    """What the profile's SOCKS5 proxy relays, as the launch takes it without a check on start: the network's last
    check (full, web_ports: 80/443 only, none), else full (udp_associate is the user's word); None: no UDP ASSOCIATE."""
    if not ctx.network_udp:
        return None
    last = (ctx.network_check or {}).get("udp")
    return str(last) if last in {"full", "web_ports", "none"} else "full"


def quic_relayed(env: BrowserEnvironmentConfig, ctx: Context) -> bool:
    """QUIC/HTTP-3 through the SOCKS5 proxy's UDP (--lds-quic-relay, by the WebRTC relay): what the launch passes
    unless the check on start finds the proxy relays no UDP or no QUIC (BrowserRuntimeManager._build_spec)."""
    feats = set((ctx.build_patch or {}).get("features", []))
    return bool(
        env.quic
        and env.webrtc_policy != "off"
        and proxy_udp(ctx) in {"full", "web_ports"}
        and (ctx.network_check or {}).get("quic") != "failed"
        and ctx.isolation != "os"
        and {"udp_relay", "quic_udp_relay"} <= feats
    )


def _ip_family_status(env: BrowserEnvironmentConfig, ctx: Context, patched: set[str]) -> str:
    """auto is the browser's own behaviour. ipv4: --lds-ipv4-only (feature ipv4_only) in the network service; without
    it a proxy-mode profile still has its LDS gateway (IPv6 targets refused, the proxy resolves names), any other route
    nothing."""
    if ip_family(env, ctx.network_kind) == "auto":
        return NATIVE
    if "ipv4_only" in patched:
        return PATCHED
    return NATIVE if ctx.network_kind in PROXY_MODE_KINDS else UNSUPPORTED


def _timezone(env: BrowserEnvironmentConfig, ctx: Context, r: Report, route: str, source: str) -> None:
    """The zone pages will see (the profile's, else the exit's, else this machine's) against the exit's, by name:
    detectors compare IANA names, and two zones with today's offsets still differ by name."""
    from lds.diagnostics.service import same_zone_name

    fld = "environment.timezone"
    exit_tz = (ctx.network_check or {}).get("timezone")
    checked = bool((ctx.network_check or {}).get("checked_at"))
    zone: str | None
    if env.timezone and not (env.follow_exit and exit_tz):  # follow_exit: the exit's zone wins over the field
        zone, whose = env.timezone, f"profile timezone {env.timezone}"
    elif exit_tz:
        zone, whose = exit_tz, ""
        r.add("info", "timezone_from_network", f"each start takes the exit's zone {exit_tz} ({source})", fld)
    else:
        zone, whose = ctx.host_timezone, f"this machine's timezone {ctx.host_timezone}"
        host = f"this machine's zone ({ctx.host_timezone or 'unknown'})"
        # following a network's exit, a start locates it, else runs with the fallback (BrowserRuntimeManager
        # .located_exit)
        then = (
            f"each start tests the exit; one it cannot locate runs with {host} and says so in its status"
            if env.follow_exit and ctx.network_kind
            else f"{host} applies"
        )
        r.add(  # info: the default on a fresh install; a UTC or mismatching result warns below
            "info",
            "timezone_network_unknown",
            "the timezone comes from the exit, but "
            + (f"the {source} located no zone" if checked else f"{route} is not checked yet (Network Center)")
            + f": {then}",
            fld,
        )
    if zone and is_utc(zone):
        r.add(
            "warning",
            "timezone_utc",
            f"pages see {zone}: UTC or a fixed-offset Etc/* zone, which consumer devices do not report, and "
            "fingerprinting sites flag it against an IP outside UTC; check the network with a GeoIP database or "
            "a geolocation service, or choose a zone",
            fld,
        )
    if exit_tz and zone and whose:
        if not same_zone_name(zone, exit_tz):
            r.add(
                "warning",
                "timezone_vs_network",
                f"{whose} differs from the exit's zone {exit_tz} ({source}): sites compare the IP location's zone "
                "name with the browser's",
                fld,
            )
        else:
            r.add("info", "timezone_matches_network", f"the timezone {zone} matches the exit's ({source})", fld)


def _follow_exit(env: BrowserEnvironmentConfig, ctx: Context, r: Report, route: str, source: str) -> None:
    """Everything a page ties to a place follows the exit: what this start will take from it."""
    from lds.services import exit_locale
    from lds.services.chrome_ranges import target_os

    fld = "environment.follow_exit"
    if not env.follow_exit:  # the profile's own values apply (the editor says so)
        return
    net = ctx.network_check or {}
    cc = net.get("country_code")
    langs = exit_locale.languages_of(cc, "chromium", target_os(env))
    if langs is None:
        then = ("each start tests the exit; one it cannot locate runs with the profile's languages and locale and "
                "says so in its status" if ctx.network_kind
                else "until then the profile's languages and locale apply")  # fmt: skip
        r.add("info", "place_network_unknown", f"the time zone, position, languages and locale follow the exit, but "
              f"{route} has no located country yet (Network Center: check it): {then}", fld)  # fmt: skip
        return
    locale = exit_locale.chrome_locale(exit_locale.locale_of(cc) or langs[0], target_os(env))  # Chrome's UI locale
    r.add("info", "place_from_network", f"each start takes the exit's country {cc}: languages {', '.join(langs)} "
          f"(Accept-Language too), locale {locale}, its time zone and position ({source})", fld)  # fmt: skip


def _ip_family(env: BrowserEnvironmentConfig, ctx: Context, r: Report) -> None:
    fld = "environment.ip_family"
    fam = ip_family(env, ctx.network_kind)
    if fam == "ipv4" and r.params.get("ip_family") == UNSUPPORTED:
        r.add(
            "warning",
            "ip_family_unsupported",
            "IPv4 only for the browser's own connections needs an LDS build with the feature ipv4_only "
            "(--lds-ipv4-only): without it HTTP still uses IPv6 where this machine has it. WebRTC gathers no IPv6 "
            "candidates (stock field trial WebRTC-IPv6Default)",
            fld,
        )
    elif fam == "ipv4" and ctx.network_kind in PROXY_MODE_KINDS:
        r.add(
            "info",
            "ip_family_proxy",
            "IPv4 only: the profile's LDS gateway refuses IPv6 addresses and WebRTC gathers no IPv6 candidates; the "
            "proxy resolves site names and picks the address family on its side",
            fld,
        )
    elif (
        fam == "auto"
        and ctx.host_ipv6
        and ip_family(env.model_copy(update={"ip_family": None}), ctx.network_kind) == "ipv4"
    ):
        # the user's auto where LDS itself would pick ipv4
        r.add(
            "info",
            "ip_family_auto",
            "WebRTC can show an address (STUN over IPv4) while pages may load over IPv6 on a dual-stack host: sites "
            "comparing the two ('IP addresses are different') see two addresses; set ip_family to ipv4",
            fld,
        )


def _tcp_plan(env: BrowserEnvironmentConfig, ctx: Context) -> tuple[str, str]:
    """(mechanism, issue code) of the profile's TCP SYN (lds.network.tcpfp.plan)."""
    key = emulation.tcp_signature(env)
    return tcpfp.plan(key, env.tcp_fingerprint, ctx.isolation, ctx.network_kind, ctx.tcp_fingerprint_available,
                      ctx.host)  # fmt: skip


def _cpu_affinity(env: BrowserEnvironmentConfig, ctx: Context, r: Report) -> None:
    """whether the cores the page is told about (hardwareConcurrency) are the ones its workers run on:
    cpu_cores, else by default hardwareConcurrency below this host's count, at least MIN_CORES."""
    hc, fld = env.hardware_concurrency, "resource_limits.cpu_cores"
    cores = cpu_affinity.cores(ctx.cpu_cores, hc, ctx.host_cpus)
    if cores is None:
        return
    if not cpu_affinity.supported():
        r.add("info", "cpu_affinity_unsupported", "the browser is not held to fewer CPUs on macOS (no CPU affinity "
              f"there): Web Workers and V8 run on all {ctx.host_cpus} CPUs, which a page timing parallel work sees",
              fld)  # fmt: skip
        return
    if not cpu_affinity.applies((ctx.build_patch or {}).get("features", [])):
        r.add("info", "cpu_affinity_build", "the browser is not held to fewer CPUs with this build: its SwiftShader "
              "starts its threads outside them (on Windows it never starts them and the page hangs; patch 0093): it "
              f"runs on all {ctx.host_cpus} CPUs", fld)  # fmt: skip
        return
    if cores >= ctx.host_cpus:  # cpu_cores', or the minimum on a host of so few
        r.add("info", "cpu_cores_all", f"{cores} CPUs are not below this host's {ctx.host_cpus}: the browser runs on "
              "all of them", fld)  # fmt: skip
        return
    held = f"the browser runs on {cores} of this host's {ctx.host_cpus} logical CPUs"
    asked = math.ceil(ctx.cpu_cores) if ctx.cpu_cores else hc
    if asked and asked < cores:  # raised to MIN_CORES
        r.add("info", "cpu_cores_minimum", f"{held}: never fewer than {cpu_affinity.MIN_CORES} (with 1 or 2 Chromium "
              "hung on Windows)" + (f", so a page timing parallel work sees {cores}, not hardwareConcurrency {hc}"
                                    if hc and hc != cores else ""), fld)  # fmt: skip
    elif hc and cores != hc:
        r.add("warning", "cpu_cores_hardware_concurrency", f"{held} while hardwareConcurrency says {hc}: a page "
              f"timing parallel work sees {cores}", fld)  # fmt: skip
    elif ctx.cpu_cores is None:
        r.add("info", "cpu_affinity_default", f"{held}, as many as hardwareConcurrency (by default where it is below "
              "the host's; resource_limits.cpu_cores sets another count)", fld)  # fmt: skip


def _tcp_fingerprint(env: BrowserEnvironmentConfig, ctx: Context, r: Report) -> None:
    _mechanism, code = _tcp_plan(env, ctx)
    if code:
        level, text = tcpfp.ISSUES[code]
        label, host = tcpfp.label(emulation.tcp_signature(env)), tcpfp.HOST_LABEL.get(ctx.host, ctx.host)
        r.add(level, code, text.format(label=label, host=host), "environment.tcp_fingerprint")


def validate(env: BrowserEnvironmentConfig, ctx: Context) -> Report:
    r = Report()
    if ctx.runtime == "android_avd":
        # the emulator reaches its network through -http-proxy (no LDS gateway) and gets no Chromium switches
        ignored = [*ANDROID_ENV, "webrtc_policy", *ANDROID_STORAGE]
        r.params = {"android": "VM (Android Emulator)"} | dict.fromkeys(ignored, UNSUPPORTED)
        if ctx.isolation != "vm":
            r.add("info", "isolation_vm", "Android AVD profiles always run in a VM (isolation 'vm')", "isolation")
        default = BrowserEnvironmentConfig()
        on = [f"environment.{k}" for k in ANDROID_ENV if getattr(env, k) != getattr(default, k)]
        on += ["environment.webrtc_policy"] if env.webrtc_policy == "off" else []
        on += [f"storage.{k}" for k, v in ANDROID_STORAGE.items() if ctx.storage.get(k) == v]
        if on:
            r.add(
                "info",
                "android_network_protections_unsupported",
                f"not applied to an Android VM: {', '.join(on)}. The emulator reaches the network through its own "
                "HTTP proxy setting, without the LDS gateway, and takes no Chromium switches or prefs",
                on[0],
            )
        return r
    if ctx.isolation == "vm":
        r.add(
            "error",
            "vm_unsupported",
            "browser profiles cannot run in a VM; choose process or os isolation",
            "isolation",
        )
    if ctx.isolation == "os" and not ctx.os_isolation_available:
        r.add(
            "error",
            "os_isolation_unavailable",
            "OS isolation needs Linux network namespaces through the running lds-helper",
            "isolation",
        )
    if ctx.build_version is None:
        r.add("error", "no_browser", NO_BUILD, "browser_build_id")
        return r
    env = resolve_for_build(env, ctx.build_version)
    r.params = _param_status(env, ctx)
    r.accuracy = param_accuracy(env, r.params, set((ctx.build_patch or {}).get("features", [])))
    if why := refusal(ctx.build_patch):
        r.add("error", "build_unverified", BUILD_UNVERIFIED.format(why), "browser_build_id")
    major = ctx.build_version.split(".", 1)[0]
    from lds.services import chrome_ranges

    ch, feats = env.client_hints, (ctx.build_patch or {}).get("features", [])
    full = ch.full_version if ch and ch.full_version and "ch_full_version" in feats else ctx.build_version
    # the count the page sees without one of the profile's: cpu_cores' when the launch applies them, else this host's
    held = cpu_affinity.cores(ctx.cpu_cores, None, ctx.host_cpus) if cpu_affinity.applies(feats) else None
    cores = held or ctx.host_cpus
    r.ranges = chrome_ranges.check(env, int(major), ctx.host, r.add, snapshot=ctx.snapshot, full_version=full,
                                   threads=min(cores, ctx.host_cpus))  # fmt: skip

    # UA / Client Hints vs actual browser version
    if env.user_agent and "Chrome/" in env.user_agent and f"Chrome/{major}." not in env.user_agent:
        r.add(
            "warning",
            "ua_version_mismatch",
            f"User-Agent declares a Chrome version different from the running build ({major})",
            "user_agent",
        )
    if env.client_hints:
        chromes = {"Chromium", "Google Chrome"}
        versions = {b.version.split(".")[0] for b in env.client_hints.brands or [] if b.brand in chromes}
        if versions and versions != {major}:
            r.add(
                "warning",
                "ch_version_mismatch",
                f"Client Hints brands declare {sorted(versions)}, build is {major}",
                "client_hints",
            )
        if env.user_agent and ("Mobile" in env.user_agent) != env.client_hints.mobile:
            r.add(
                "warning", "ch_mobile_mismatch", "UA 'Mobile' token and Client Hints 'mobile' disagree", "client_hints"
            )
    # an x86 identity on an Apple Silicon host is warned about, not emulated (macOS hosts build arm64
    # only: no x86 raster, audio or NaN there)
    if host_arm64() and emulation.raster_arch(env).startswith("x64"):
        r.add("warning", "x86_identity_on_arm_host", X86_ON_ARM, "client_hints")
    engine = chrome_ranges.ua_engine(env.user_agent or "")
    if engine in ENGINE_NAMES:
        uadata = "navigator.userAgentData" + ("" if env.client_hints else " (with this build's brands)")
        vendor = "" if env.vendor else ", navigator.vendor ('Google Inc.')"
        r.add(
            "warning",
            "engine_mismatch",
            f"the User-Agent names {ENGINE_NAMES[engine]}, but the profile runs on Chromium (Blink); these still "
            f"show Chromium: {uadata}{vendor}, {BLINK_SURFACES}. LDS has no second engine for browser profiles",
            "user_agent",
        )
    elif env.user_agent and env.client_hints is None and "Chrome/" not in env.user_agent:
        r.add(
            "info",
            "uadata_present",
            "navigator.userAgentData still exists in Chromium; a non-Chromium UA cannot remove it",
            "user_agent",
        )

    # OS declared by template vs host OS
    if ctx.template and ctx.template.os not in {"any", ctx.host}:
        r.add(
            "info",
            "os_emulated",
            f"template declares {ctx.template.os}; the browser really runs on {ctx.host} (fonts, GPU, codecs "
            "and OS behaviour are those of the host)",
            "template_id",
        )
    if ctx.template and ctx.template.compatibility_preset:
        r.add(
            "info",
            "compat_preset",
            f"'{ctx.template.name}' is a compatibility preset, not a real {ctx.template.os} runtime",
            "template_id",
        )
    if ctx.runtime == "chromium_mobile" and not env.mobile:
        r.add(
            "warning",
            "mobile_runtime_without_mobile",
            "mobile runtime selected but environment.mobile is false",
            "environment.mobile",
        )

    # Metrics
    if (
        env.viewport
        and env.screen
        and (env.viewport.width > env.screen.width or env.viewport.height > env.screen.height)
    ):
        r.add("error", "viewport_exceeds_screen", "viewport is larger than the screen", "environment.viewport")
    if env.mobile and env.touch is False:
        r.add("warning", "mobile_without_touch", "mobile emulation without touch input", "environment.touch")
    if env.mobile and not env.viewport:
        r.add("warning", "mobile_without_viewport", "mobile emulation without a viewport size", "environment.viewport")
    if chrome_ranges.target_os(env) == "android" and not env.pdf_viewer:  # emulation.profile_prefs
        r.add(
            "info",
            "android_no_pdf_viewer",
            "Chrome on Android has no PDF viewer: navigator.plugins is empty, navigator.pdfViewerEnabled is false and "
            "PDFs download (Chromium pref plugins.always_open_pdf_externally)",
            "environment.platform",
        )
    if env.portable_rendering:
        r.add("info", "portable_rendering", PORTABLE_RENDERING, "environment.portable_rendering")

    # Language / locale
    if env.locale and env.languages and env.locale.split("-")[0].lower() != env.languages[0].split("-")[0].lower():
        r.add(
            "warning",
            "locale_language_mismatch",
            f"locale {env.locale} differs from the primary language {env.languages[0]}",
            "environment.locale",
        )

    # Unsupported knobs
    for name in ("client_hints", "platform", "hardware_concurrency", "device_memory", "color_depth", "vendor",
                 "locale", "timezone", "screen", "viewport", "color_scheme", "forced_colors", "max_fps",
                 "webgl_max_contexts", "media_hw"):  # fmt: skip
        if getattr(env, name) is not None and r.params.get(name) == UNSUPPORTED:
            lacks = "that LDS patch feature"
            if (
                name == "client_hints"
                and build_brands(env)
                and "client_hints" in (ctx.build_patch or {}).get("features", [])
            ):
                lacks = "ch_build_grease, which sends the build's own brands for a brand list left out"
            r.add(
                "warning",
                f"{name}_unsupported",
                f"{name} cannot be set on this build (it lacks {lacks}); the real value is reported",
                f"environment.{name}",
            )
    ch, built = env.client_hints, (ctx.build_patch or {}).get("features", [])
    if ch is not None and ch.brand and build_brands(env) and "ch_brand" not in built:
        r.add(
            "warning",
            "client_hints_brand_unsupported",
            f"client_hints.brand {ch.brand!r} needs the LDS patch feature ch_brand (patch 0060); this build sends its "
            "own Chromium brand list",
            "environment.client_hints.brand",
        )
    if ch is not None and ch.full_version and ch.full_version_list is None and "ch_full_version" not in built:
        r.add(
            "info",
            "client_hints_full_version_unsupported",
            f"client_hints.full_version {ch.full_version} needs the LDS patch feature ch_full_version (patch 0060); "
            "this build sends its own full version",
            "environment.client_hints.full_version",
        )
    if env.keep_active and r.params["keep_active"] != PATCHED:
        r.add(
            "warning",
            "keep_active_partial",
            "background throttling is off, but document.visibilityState (patch 0004, keep_visible) and focus "
            "(patch 0013, keep_focused) follow the real tab/window without an LDS build that has both",
            "environment.keep_active",
        )
    feats = set((ctx.build_patch or {}).get("features", []))
    if env.color_depth not in (None, 24) and r.params["color_depth"] == PATCHED and "color_media" not in feats:
        r.add(
            "warning",
            "color_depth_css_host",
            f"screen.colorDepth reports {env.color_depth}, but the CSS media feature (color) still reports this "
            "host's 8 bits per component: the build lacks color_media (patch 0002)",
            "environment.color_depth",
        )
    if env.mobile and r.params["viewport"] == UNSUPPORTED:
        r.add(
            "warning",
            "mobile_unsupported",
            "mobile viewport behaviour (<meta name=viewport>, overlay scrollbars, window at 0,0) needs the LDS build "
            "with patch 0012 (feature viewport); the page lays out as on a desktop",
            "environment.mobile",
        )
    if env.color_scheme == "no-preference" and r.params["color_scheme"] == PATCHED:
        r.add(
            "info",
            "color_scheme_light",
            "Chromium has no 'no-preference' color scheme: like a device without a preference, pages see light",
            "environment.color_scheme",
        )
    _shader_precision(env, r, ctx)
    _swiftshader_extensions(env, r, ctx)
    _webgl_render(env, r, ctx)
    if env.webgl_caps and r.params["webgl_caps"] == UNSUPPORTED:
        r.add(
            "warning",
            "webgl_caps_unsupported",
            "WebGL extension allow-lists and limit clamps need the LDS-patched Chromium with patch 0005 "
            "(feature webgl_caps); without it the host's WebGL is reported"
            + (
                "; WebGL2 is turned off for HTML canvases only (OffscreenCanvas keeps it)"
                if not env.webgl_caps.webgl2
                else ""
            ),
            "environment.webgl_caps",
        )
    _webgl(env, r, ctx)
    _webgpu(env, r, ctx)
    _identity_and_noise(env, r, ctx.host, set((ctx.build_patch or {}).get("features", [])), ctx.gpu_baseline)
    _privacy(env, r)
    _build_options(env, r, set((ctx.build_patch or {}).get("features", [])))
    _api_platform(env, r)
    _screen_window(env, r)
    if env.fonts and r.params["fonts"] == UNSUPPORTED:
        r.add(
            "warning",
            "fonts_unsupported",
            f"font sets are applied through a per-profile fontconfig (Linux, or an LDS build with its own fontconfig); "
            f"on {ctx.host} with this build the host's fonts are visible",
            "environment.fonts",
        )
    _core_fonts(env, r, ctx)
    if env.audio_output and r.params["audio_output"] == UNSUPPORTED:
        r.add(
            "warning",
            "audio_output_unsupported",
            f"the audio output format needs an LDS build with patch 0068 (audio_live) or, on Linux, a PulseAudio "
            f"server of the profile; on {ctx.host} this build reports the host's audio output",
            "environment.audio_output",
        )
    elif env.audio_output and r.params["audio_output"] == UNAVAILABLE:
        r.add(
            "error",
            "pulseaudio_missing",
            "the audio output format runs a PulseAudio server for the profile; install it (apt install pulseaudio)",
            "environment.audio_output",
        )
    if env.cpu_throttling_rate and env.cpu_throttling_rate > 1:
        if r.params["cpu_throttling_rate"] == UNSUPPORTED:
            r.add(
                "error",
                "cpu_throttling_unsupported",
                "CPU throttling needs an LDS Chromium build with patch 0070 (cpu_throttling); DevTools is not used",
                "environment.cpu_throttling_rate",
            )
        else:
            r.add(
                "info",
                "cpu_throttling_js_threads",
                "CPU throttling slows the page's main thread and its workers alike; audio, GPU and the compositor run "
                "at this machine's speed",
                "environment.cpu_throttling_rate",
            )

    # Permissions vs API availability
    if env.geolocation is None and ctx.permissions.get("geolocation") == "granted":
        r.add(
            "info",
            "geolocation_real",
            "geolocation is granted without coordinates: the host's real location provider (if any) answers",
            "permissions",
        )
    if env.geolocation is not None and ctx.permissions.get("geolocation") == "denied":
        r.add(
            "warning",
            "geolocation_denied",
            "coordinates are set but the geolocation permission is denied",
            "permissions",
        )
    from lds.runtime.browser.emulation import SENSOR_PERMISSIONS, unapplied_permissions

    if unapplied := unapplied_permissions(ctx.permissions):
        r.add(
            "warning",
            "permission_unsupported",
            f"not applied: {', '.join(unapplied)}. Chromium has no setting for them (it always grants clipboard-write "
            "and screen-wake-lock; background-sync and payment-handler are allowed or blocked, never prompted)",
            "permissions",
        )
    overridden = sorted(
        f"{n}={ctx.permissions[n]}" for n in SENSOR_PERMISSIONS if ctx.permissions.get(n, "denied") != "denied"
    )
    if env.block_sensors and overridden:
        r.add(
            "warning",
            "sensors_blocked",
            f"block_sensors denies the motion sensors; the permission settings {', '.join(overridden)} are not applied",
            "permissions",
        )

    # Media
    if ctx.fake_microphone and ctx.microphone_file:
        issue = wav_issue(ctx.microphone_file)
        if issue:
            r.add(issue[0], "microphone_file_unrealistic", issue[1], "media.microphone_file")
    # patch 0066: a file, tone or silence is a WAV the engine plays; 0068: a stream too (LDS's ring) and the output
    # format; without 0068 PulseAudio for a stream or Linux's output format
    features = (ctx.build_patch or {}).get("features", [])
    file_mic = "audio_devices" in features and (not ctx.microphone_stream or "audio_live" in features)
    output_pulse = ctx.host == "linux" and env.audio_output is not None and "audio_live" not in features
    pulse_needed = not file_mic or output_pulse
    if ctx.virtual_microphone and not ctx.pulseaudio_available and pulse_needed:
        r.add(
            "error",
            "pulseaudio_missing",
            "the virtual microphone runs a PulseAudio server for the profile; install it (apt install pulseaudio)",
            "media.microphone",
        )
    file_cameras = "file_cameras" in (ctx.build_patch or {}).get("features", [])  # 0065 leaves the microphones
    if ctx.virtual_microphone and ctx.camera_backend == "chromium_fake_capture" and not file_cameras:
        r.add(
            "error",
            "virtual_mic_with_fake_capture",
            "a fake-capture camera turns on Chromium's fake device, which replaces every microphone; use a "
            "v4l2loopback camera or none",
            "media.microphone",
        )
    if ctx.fake_microphone and ctx.camera_backend in {"v4l2loopback", "host_device"}:
        r.add(
            "error",
            "fake_mic_hides_cameras",
            "the fake microphone uses Chromium's fake capture device, which "
            "replaces every camera; bind a chromium_fake_capture camera or none",
            "media.microphone",
        )
    # media_devices-1: a profile without its own camera lists none (0065's empty list; on Linux 0050's too) or its
    # class's; a build without them lists this machine's cameras, and without 0066 its microphones and speakers
    hidden = file_cameras or (ctx.host == "linux" and "video_devices" in features)
    if ctx.camera_backend is None and not hidden:
        r.add(
            "warning" if ctx.permissions.get("camera") == "granted" else "info",
            "camera_host",
            "no camera of the profile's own: this build lists this machine's cameras (enumerateDevices), and with "
            "the camera permission granted they are exposed; an LDS build with patch 0065 lists none",
            "camera_id",
        )
    if (
        not ctx.virtual_microphone
        and not ctx.fake_microphone
        and "audio_devices" not in features
        and not (output_pulse)
    ):
        r.add(
            "info",
            "audio_host",
            "no microphone of the profile's own: this build lists this machine's microphones and speakers; an LDS "
            "build with patch 0066 lists none (or the device class's)",
            "media.microphone",
        )

    # Network
    if ctx.network_kind in {"wireguard", "openvpn"} and ctx.isolation != "os":
        r.add(
            "error",
            "tunnel_needs_os_isolation",
            f"{ctx.network_kind} applies to the whole network stack and needs OS isolation (Linux netns)",
            "network_id",
        )
    net = ctx.network_check or {}
    route = f"network {net['network']!r}" if net.get("network") else "this machine's exit"
    source = f"last check of {route} at {net.get('checked_at')}" + (
        f", {net['geo_source']}" if net.get("geo_source") else ""
    )
    _timezone(env, ctx, r, route, source)
    _follow_exit(env, ctx, r, route, source)
    _ip_family(env, ctx, r)
    _tcp_fingerprint(env, ctx, r)
    _cpu_affinity(env, ctx, r)
    if env.tls_min_version == "tls1.3":  # BoringSSL then offers no TLS 1.2 cipher suite at all
        r.add(
            "warning",
            "tls_min_version_ciphers",
            "with a TLS 1.3 minimum Chromium's ClientHello offers only the 3 TLS 1.3 cipher suites instead of "
            "Chrome's 15 (JA3/JA4 'd03' where every Chrome sends 'd15'): no browser sends that handshake",
            "environment.tls_min_version",
        )
    g, lat, lon = env.geolocation, net.get("latitude"), net.get("longitude")
    if g and lat is not None and lon is not None and abs(g.latitude - lat) < 1e-6 and abs(g.longitude - lon) < 1e-6:
        r.add(
            "info",
            "geolocation_matches_network",
            f"the coordinates match where the network's exit IP is located ({source}); IP geolocation is "
            "approximate (city level)",
            "environment.geolocation",
        )
    if ctx.network_kind == "socks4":
        r.add("warning", "socks4_local_dns", SOCKS4_LOCAL_DNS, "network_id")
    if env.block_trackers and ctx.network_kind not in PROXY_MODE_KINDS:
        r.add(
            "info",
            "block_trackers_unsupported",
            "tracker blocking works in the profile's LDS gateway, which only proxy and SSH networks use: with "
            + (f"a {ctx.network_kind} network" if ctx.network_kind else "no network")
            + " nothing is blocked",
            "environment.block_trackers",
        )
    elif env.block_trackers and not ctx.blocklist_domains:
        r.add(  # info: a new profile has blocking on by default, and the UNAVAILABLE status already says it
            "info",
            "block_trackers_no_lists",
            "tracker blocking is on, but no block list is imported (Settings → Network): nothing is blocked",
            "environment.block_trackers",
        )
    elif env.block_trackers:
        r.add(
            "info",
            "block_trackers",
            f"the profile's LDS gateway refuses connections to {ctx.blocklist_domains} listed domains and their "
            "subdomains, and its UDP relay resolves none of them (QUIC) (by host name; requests to bare IP "
            "addresses are not filtered); sites see fewer requests",
            "environment.block_trackers",
        )
    proxy_mode = ctx.network_kind in PROXY_MODE_KINDS and ctx.isolation != "os"
    relay_build = "udp_relay" in (ctx.build_patch or {}).get("features", [])
    relayed = proxy_udp(ctx)
    udp_relay = relayed in {"full", "web_ports"} and relay_build
    # auto is resolved at launch: no UDP around a proxy, else the default route only (as TCP goes)
    becomes = "webrtc_policy auto resolves to" if env.webrtc_policy == "auto" else "webrtc_policy is set to"
    # the launch's relay runs for every proxy (UDP through it or not), and with patch 0003's placeholder
    # network Chrome's own policy stays (BrowserRuntimeManager._build_spec)
    mdns_relay = (
        relay_build
        and ctx.network_kind in PROXY_MODE_KINDS
        and (proxy_mode or relayed != "full")
        and "webrtc_mdns_host" in (ctx.build_patch or {}).get("features", [])
        and env.webrtc_policy in {"auto", "default"}
    )
    # Chrome on Android has no mDNS responder and names the phone's own address (devicelab.resolve.ANDROID_ICE)
    phone = {"android_ice", "api_platform"} <= set((ctx.build_patch or {}).get("features", []))
    candidate = (
        "the page gets one host candidate as from Chrome on Android, with a home address made for the profile"
        if phone and emulation.api_platform(env) == "android"
        else "the page gets one mDNS host candidate as from Chrome"
    )
    if env.webrtc_policy == "off":
        pass  # nothing is forced: see _privacy
    elif proxy_mode and udp_relay and relayed == "web_ports":
        web = "the network's last check found that the SOCKS5 proxy relays UDP only to ports 80/443: "
        web += "QUIC goes through it, " if quic_relayed(env, ctx) else "QUIC is not relayed (HTTP/3 over TCP), "
        if mdns_relay:
            web += (
                "WebRTC keeps Chrome's own policy (default) on one placeholder network (LDS patch 0003): "
                f"{candidate}, never an address of this machine; its UDP goes "
                "through the proxy to ports 80/443 only (a TURN server on 443/udp works, TURN on other ports gets no "
                "reply)" + _stun_tiers(env, "web_ports")
            )
        elif env.webrtc_policy in {"auto", "disable_non_proxied_udp"}:
            web += (
                f"WebRTC sends no UDP ({becomes} disable_non_proxied_udp; calls need TURN over TCP) because STUN/TURN "
                "use other ports. A TURN server on 443/udp would pass the proxy: webrtc_policy "
                "default_public_interface_only lets WebRTC use it"
            )
        else:
            web += (
                "WebRTC UDP goes through it to ports 80/443 only (webrtc_policy is set to "
                "default_public_interface_only): a TURN server on 443/udp works, TURN on other ports gets no reply"
                + _stun_tiers(env, "web_ports")
            )
        r.add("info", "webrtc_web_ports", web, "environment.webrtc_policy")
    elif mdns_relay and proxy_mode and udp_relay:
        r.add(
            "info",
            "webrtc_mdns_host",
            "WebRTC UDP goes through the SOCKS5 proxy (LDS patch 0003) with Chrome's own policy (default): its one "
            f"network is a placeholder, so {candidate}, never an address of this machine, and nothing is announced on "
            "this machine's LAN" + _stun_tiers(env, "full"),
            "environment.webrtc_policy",
        )
    elif mdns_relay:
        r.add(
            "info",
            "webrtc_mdns_host",
            ("the proxy carries no UDP" if proxy_mode else "the namespace's proxy carries no UDP")
            + ("; the network's last check found it relays none" if relayed == "none" else "")
            + ": WebRTC keeps Chrome's own policy (default) on one placeholder network (LDS patch 0003), "
            f"so {candidate}, never an address of this machine; the LDS "
            "relay drops every WebRTC datagram, whatever prefs, extensions or policies say (calls need TURN over "
            "TCP), and resolves STUN/TURN names through the proxy" + _stun_tiers(env, "none"),
            "environment.webrtc_policy",
        )
    elif (
        proxy_mode
        and udp_relay
        and env.webrtc_policy not in {"default_public_interface_only", "disable_non_proxied_udp"}
    ):
        r.add(
            "info",
            "webrtc_forced",
            f"WebRTC UDP goes through the SOCKS5 proxy (LDS patch); {becomes} default_public_interface_only so this "
            "machine's addresses are not offered as candidates",
            "environment.webrtc_policy",
        )
    elif proxy_mode and udp_relay and env.webrtc_policy == "disable_non_proxied_udp":
        r.add(
            "info",
            "webrtc_no_udp",
            "the SOCKS5 proxy relays UDP, but webrtc_policy disable_non_proxied_udp lets WebRTC send no UDP at all "
            "(calls need TURN over TCP); default_public_interface_only sends WebRTC UDP through the proxy (LDS "
            "patch) without offering this machine's addresses",
            "environment.webrtc_policy",
        )
    elif proxy_mode and not udp_relay and env.webrtc_policy != "disable_non_proxied_udp":
        r.add(
            "info",
            "webrtc_forced",
            f"in browser proxy mode {becomes} disable_non_proxied_udp so WebRTC cannot send UDP around the proxy"
            + (
                "; the LDS build's relay also drops every WebRTC datagram, whatever prefs, extensions or policies say, "
                "and resolves STUN/TURN names through the proxy (resolve only)"
                + ("; the network's last check found the proxy relays no UDP" if relayed == "none" else "")
                if relay_build
                else "; an LDS-patched Chromium build relays WebRTC UDP through this SOCKS5 proxy instead"
                if ctx.network_udp
                else ""
            ),
            "environment.webrtc_policy",
        )
    elif (
        ctx.isolation == "os"
        and ctx.network_kind in PROXY_MODE_KINDS
        and relayed != "full"
        and env.webrtc_policy != "disable_non_proxied_udp"
    ):
        r.add(
            "info",
            "webrtc_forced",
            "the namespace's proxy carries no UDP"
            + (" but to ports 80/443 (its last check), which WebRTC does not use" if relayed == "web_ports" else "")
            + f": {becomes} disable_non_proxied_udp",
            "environment.webrtc_policy",
        )
    elif (
        not proxy_mode
        and env.webrtc_policy in {"auto", "default"}
        and "webrtc_mdns_direct" in (ctx.build_patch or {}).get("features", [])
    ):
        r.add(
            "info",
            "webrtc_mdns_host",
            "WebRTC keeps to the network's default route with Chrome's own policy (default) on one placeholder "
            f"network (LDS patches 0003 and 0092): {candidate}, never an address of this machine or its namespace, and "
            "nothing is announced on its LAN",
            "environment.webrtc_policy",
        )
    elif ctx.isolation == "os" and env.webrtc_policy in {"default", "default_public_and_private_interfaces"}:
        r.add(
            "warning",
            "webrtc_namespace_host_candidates",
            f"webrtc_policy {env.webrtc_policy}: WebRTC can offer the addresses of the profile's network namespace "
            "(tunnel or UDP relay device) as host candidates (as mDNS .local names unless a page has camera or "
            "microphone access); default_public_interface_only offers none",
            "environment.webrtc_policy",
        )
    if quic_relayed(env, ctx):
        wt = "webtransport_udp_relay" in (ctx.build_patch or {}).get("features", [])
        r.add(
            "info",
            "quic_relayed",
            "QUIC/HTTP-3 goes through the SOCKS5 proxy's UDP, by the same relay as WebRTC (LDS patch 0018)"
            + (", WebTransport too" if wt else "; WebTransport is refused behind the proxy (an older build)")
            + "; when the check on start finds that the proxy relays no UDP or no QUIC, HTTP/3 sites load over TCP",
            "environment.quic",
        )
    elif env.quic and proxy_mode:
        r.add(
            "info",
            "quic_tcp_in_proxy_mode",
            "through a proxy Chromium speaks no QUIC, so HTTP/3 sites load over TCP; QUIC through the proxy needs "
            "SOCKS5 with UDP ASSOCIATE, WebRTC not off and an LDS build with quic_udp_relay"
            + (
                "; the network's last check found this proxy relays no UDP"
                if relayed == "none"
                else "; the network's last check got no QUIC reply through this proxy"
                if (ctx.network_check or {}).get("quic") == "failed" and relayed
                else ""
            ),
            "environment.quic",
        )
    _display(env, ctx, r)
    _automation(ctx, r)
    return r


def _display(env: BrowserEnvironmentConfig, ctx: Context, r: Report) -> None:
    """Headed on the host's display, headed on an LDS-managed Xvfb, or headless: said as it is."""
    if env.headless:
        r.add("info", "headless", f"the profile is set to run headless; {HEADLESS}", "environment.headless")
    elif not ctx.display_available and ctx.xvfb_available:
        # as display.screen_size: only pages that see --lds-screen leave the X screen free to be larger
        native_screen = env.screen and "screen" in (ctx.build_patch or {}).get("features", [])
        room = " with room for Chrome's whole window (pages see --lds-screen)" if native_screen else ""
        r.add(
            "info",
            "virtual_display",
            "this machine has no display: the profile runs headed on its own LDS-managed Xvfb (a virtual X server "
            f"the size of its screen{room}, a 1920x1080 desktop when unset), stopped with the profile",
            "environment.headless",
        )
    elif not ctx.display_available and env.headless is False:
        r.add("error", "no_display", f"headful mode requested but {NO_DISPLAY}", "environment.headless")
    elif not ctx.display_available:
        r.add("warning", "headless_fallback", f"{NO_DISPLAY}, so the profile runs headless: {HEADLESS}",
              "environment.headless")  # fmt: skip


def automation_stealth(automation: dict[str, Any] | None) -> bool:
    """automation.stealth counts only with the channel whose traces it hides (cdp_enabled)."""
    return bool(automation and automation.get("cdp_enabled") and automation.get("stealth"))


def _automation(ctx: Context, r: Report) -> None:
    if not ctx.automation:
        return
    if not ctx.automation_stealth:  # LDS's own control pipe hides nothing; an automation channel is announced
        r.add(
            "info",
            "automation_webdriver",
            "automation (CDP) is on: pages see navigator.webdriver = true, as the WebDriver specification requires "
            "for a browser under automation. Turn it off for manual work: LDS's own control channel then does not "
            "mark the profile as automated (stock --disable-blink-features=AutomationControlled)",
            "automation.cdp_enabled",
        )
    elif "automation_stealth" not in (ctx.build_patch or {}).get("features", []):
        r.add("error", "automation_stealth_unsupported", STEALTH_UNSUPPORTED, "automation.stealth")
    else:  # the project's opt-in: explicit, and said in every report
        r.add(
            "info",
            "automation_webdriver",
            "automation (CDP) is on in stealth mode: pages see navigator.webdriver = false (stock "
            "--disable-blink-features=AutomationControlled with the channel) and the V8 inspector runs none of their "
            "code to describe console arguments and errors for the client (patch 0063, --lds-automation-stealth); "
            "the client's own scripts, bindings and synthetic events stay its own",
            "automation.stealth",
        )


def _privacy(env: BrowserEnvironmentConfig, r: Report) -> None:
    if env.webrtc_policy == "off" and r.params["webrtc_policy"] == UNSUPPORTED:
        r.add("error", "webrtc_off_unsupported", WEBRTC_OFF_UNSUPPORTED, "environment.webrtc_policy")
    elif env.webrtc_policy == "off":
        r.add(
            "warning",
            "webrtc_off",
            "RTCPeerConnection and webkitRTCPeerConnection are not exposed, so pages cannot open WebRTC connections: "
            "video calls and other WebRTC sites break, and no Chrome lacks RTCPeerConnection, so sites notice. "
            "getUserMedia and the other RTC* interfaces stay. disable_non_proxied_udp keeps WebRTC without UDP "
            "around the proxy",
            "environment.webrtc_policy",
        )
    if env.battery == "fixed" and r.params["battery"] == UNSUPPORTED:
        r.add("error", "battery_unsupported", BATTERY_UNSUPPORTED, "environment.battery")
    if env.strip_tracking_params and r.params["strip_tracking_params"] == UNSUPPORTED:
        r.add("error", "strip_tracking_params_unsupported", STRIP_UNSUPPORTED, "environment.strip_tracking_params")
    if env.geolocation and r.params["geolocation"] == UNSUPPORTED:
        r.add("error", "geolocation_unsupported", GEOLOCATION_UNSUPPORTED, "environment.geolocation")
    if env.global_privacy_control and emulation.google_chrome(env):
        r.add("info", "gpc_not_sent_by_chrome", "Google Chrome sends no Sec-GPC header and has no "
              "navigator.globalPrivacyControl, so this identity sends neither; Brave's does",
              "environment.global_privacy_control")  # fmt: skip
    if emulation.sends_gpc(env) and r.params["global_privacy_control"] == UNSUPPORTED:
        r.add(
            "warning",
            "gpc_unsupported",
            "Global Privacy Control uses the Chromium feature GlobalPrivacyControlForce, checked with Chromium 157 "
            "only: older builds send no Sec-GPC header, and Chromium plans to remove the feature, so check the header "
            "with a newer build before relying on it",
            "environment.global_privacy_control",
        )
    if env.webgpu == "disabled":
        r.add(
            "info",
            "webgpu_disabled",
            "WebGPU is off: navigator.gpu stays, but requestAdapter() resolves null in pages and workers, as in Chrome "
            "on a machine without WebGPU support",
            "environment.webgpu",
        )
    if env.netinfo == "4g":
        r.add(
            "info",
            "netinfo_4g",
            "navigator.connection and the ECT/RTT/Downlink hints report Chromium's typical 4G network (rtt 175 ms, "
            "downlink 1.6 Mbit/s) instead of measured values, with Chromium's own rounding and ±10% per-site noise",
            "environment.netinfo",
        )


def _webgl(env: BrowserEnvironmentConfig, r: Report, ctx: Context) -> None:
    baseline = ctx.gpu_baseline
    backend = gpu.backend_for(env, baseline)
    os_name, host = gpu.profile_os(env), gpu.host_os()
    if backend == "swiftshader":
        why = "it is chosen"
        if env.webgl == "auto":
            why = (baseline or {}).get("gpu.unusable") or "no GPU renders WebGL on this machine"
            if os_name != host:  # two modes: another OS's profile draws as its class
                why = f"the profile presents {os_name}, this machine runs {host}: it draws as the device's class"
            why += " (WebGL auto)"
        r.add(
            "info" if env.webgl == "auto" else "warning",  # a default the user did not choose is not a warning
            "webgl_swiftshader",
            f"software rendering: WebGL renders on SwiftShader ({why}; stock --use-angle=swiftshader "
            f"--enable-unsafe-swiftshader), slower than a GPU. {gpu.SWIFTSHADER_RISK}",
            "environment.webgl",
        )
        if "raster" in env.host_classes and not env.portable_rendering:  # no CPU raster class
            r.add(
                "warning",
                "raster_host_swiftshader",
                "the 2D canvas raster is left to this host (host_classes raster), so Chromium draws the 2D canvas "
                "with Skia's GPU raster on SwiftShader: shapes such as a page's 2x2 arc come out as no Chrome draws "
                "them; a raster class draws it on the CPU, as Chrome does without GPU raster",
                "environment.host_classes",
            )
    elif env.webgl == "gpu" and (baseline or {}).get("gpu.hardware") is False:
        # as the launch decides it: no display means headed on LDS's Xvfb, headless only without Xvfb
        headless = env.headless if env.headless is not None else not (ctx.display_available or ctx.xvfb_available)
        r.add(
            "info" if headless else "warning",
            "webgl_no_gpu",
            (
                "this machine has no GPU that renders WebGL: headless Chromium renders it in software, on SwiftShader, "
                "by itself"
                if headless
                else "this machine has no GPU that renders WebGL: Chromium blocklists its software GL, so pages of "
                "this headed profile get no WebGL; WebGL auto renders it in software, on SwiftShader"
            ),
            "environment.webgl",
        )
    if backend != "gpu" or not (baseline or {}).get("gpu.hardware"):
        return
    if os_name != host:
        canvas = gpu_canvas(env.model_copy(update={"webgl": backend}))
        r.add(
            "warning",
            "host_gpu_rendering",
            f"{'WebGL and the 2D canvas render' if canvas else 'WebGL renders'} on this {host} machine's GPU: "
            f"{'their pixels (readPixels, canvas exports)' if canvas else 'its pixels'} are that GPU's, not a "
            f"{os_name} device's; WebGL auto draws on SwiftShader as the device's class on every host",
            "environment.webgl",
        )
    ident = env.webgl_identity
    if ident and ident.mode == "device" and (pair := gpu.vendor_mismatch(ident.unmasked_renderer, baseline)):
        r.add("warning", "host_gpu_vendor", f"WebGL renders on this machine's {pair[1]} GPU under a {pair[0]} GPU's "
              f"identity: pixels, shader precision and {pair[1]}'s own extensions are this GPU's; WebGL swiftshader "
              "draws as the device's class, GPU identity masked reports this GPU's bucket",
              "environment.webgl")  # fmt: skip


def _webgpu(env: BrowserEnvironmentConfig, r: Report, ctx: Context) -> None:
    """WebGPU without a GPU and shaped to the device (patch 0028)."""
    from lds.runtime.browser.emulation import webgpu_software

    patched = set((ctx.build_patch or {}).get("features", []))
    software = gpu.backend_for(env, ctx.gpu_baseline) == "swiftshader"
    caps, field = env.webgpu_caps, "environment.webgpu_caps"
    if env.webgpu == "disabled":
        return
    if software and webgpu_software(env.model_copy(update={"webgl": "swiftshader"}), patched):
        ident = env.webgl_identity
        r.add(
            "info",
            "webgpu_software",
            "WebGPU runs on SwiftShader's Vulkan adapter (no GPU renders here; patch 0028 --lds-webgpu-software, stock "
            "--use-webgpu-adapter=swiftshader) at Chromium's safe level: no unsafe features, the blocklist and "
            "timestamp quantization stay. Compute and rendering run in software"
            + (
                f" with subgroup sizes {caps.subgroup_sizes[0]} to {caps.subgroup_sizes[1]}"
                if caps and caps.subgroup_sizes and "swiftshader_subgroups" in patched
                else " with 4-lane subgroups"
            )
            + (
                "; reported as the identity's GPU: isFallbackAdapter false and no fallback adapter"
                if ident and ident.mode != "host" and "webgpu_caps" in patched
                else ""
            ),
            "environment.webgpu",
        )
    elif software:
        r.add(
            "warning",
            "webgpu_no_adapter",
            "no GPU renders here: Chromium offers no WebGPU adapter (requestAdapter() resolves null), unlike Chrome on "
            "a device with a GPU; an LDS build with patch 0028 (feature webgpu_software) runs WebGPU on SwiftShader",
            "environment.webgpu",
        )
    if caps and r.params["webgpu_caps"] == UNSUPPORTED:
        r.add(
            "warning",
            "webgpu_caps_unsupported",
            "WebGPU features, limits and the preferred canvas format need the LDS-patched Chromium with patch 0028 "
            "(feature webgpu_caps); without it the adapter's own are reported",
            field,
        )
    if not caps or not software or "webgpu_software" not in patched:
        return
    ref = gpu.swiftshader_webgpu(patched)
    lacks = sorted(set(caps.features or ()) - set(ref["webgpu.features"]))
    stock = ref["webgpu.limits"]
    above = sorted(
        k
        for k, v in caps.limits.items()
        if isinstance(stock.get(k), int) and (v > stock[k] if WEBGPU_LIMITS[k][0] == "max" else v < stock[k])
    )
    if lacks:
        r.add(
            "warning",
            "webgpu_features_unavailable",
            f"{', '.join(lacks)}: SwiftShader's WebGPU adapter lacks them, so pages do not get them",
            field,
        )
    if above:
        r.add(
            "warning",
            "webgpu_limits_unavailable",
            f"{', '.join(above)}: above what SwiftShader's WebGPU adapter shows here, so pages get its value",
            field,
        )
    # The SwiftShader modes these caps alone turn on (emulation.swiftshader_flags) change WebGL as well: what the
    # WebGL caps the launch applies (gpu.resolve: with a masked identity's bucket) leave unnamed shows the raised value.
    webgl, t, changed = gpu.resolve(env, ctx.gpu_baseline, patched).webgl_caps, gpu.table(), []
    if "swiftshader_limits" in patched and gpu.raises_webgpu_limits(caps) and not gpu.raises_limits(webgl):
        raised = {k for c in ("webgl.limits", "webgl2.limits") for k, v in t["swiftshader_limits"][c].items()
                  if v != t["swiftshader"][c].get(k)}  # fmt: skip
        changed += sorted(raised - set(webgl.limits if webgl else ()))
        if "swiftshader_msaa" in patched and not (webgl and webgl.samples):
            changed.append("sample counts (2, 8 and 16 samples)")
    if (
        "swiftshader_ext" in patched
        and gpu.gained_webgpu_features(caps, patched)
        and not gpu.gained_extensions(webgl, "swiftshader_ext")
    ):
        lists = {"webgl": webgl.ext1, "webgl2": webgl.ext2} if webgl else {"webgl": None, "webgl2": None}
        # a context without an allow-list shows the ext mode's extensions
        changed += sorted(
            {x for c, own in lists.items() if own is None for x in t["swiftshader_ext"][f"{c}.extensions"]}
        )
    if changed:
        r.add(
            "warning",
            "webgpu_changes_webgl",
            "the WebGPU caps turn on SwiftShader's raised limits or extensions (--lds-swiftshader), which WebGL "
            f"shows too, unlike stock SwiftShader: {', '.join(changed)}; name the device's in environment.webgl_caps",
            field,
        )


def _canvas_2d(env: BrowserEnvironmentConfig, r: Report) -> str:
    """Where the launch draws the 2D canvas (emulation.native_flags)."""
    if env.portable_rendering:
        return "the 2D canvas is drawn on the CPU in Skia's baseline code paths (portable_rendering), in fp32"
    how = r.params.get("raster_arch")
    if how == PATCHED:
        return "the 2D canvas is drawn on the CPU in the device class's raster, in fp32"
    if how == UNAVAILABLE:
        return "the 2D canvas is drawn on the CPU in this host's raster (the class is unavailable), in fp32"
    # a raster left to this host or a build without raster_arch: Skia's GPU raster on SwiftShader
    return "the 2D canvas is drawn on SwiftShader too, its half types at the same binary16"


def _shader_precision(env: BrowserEnvironmentConfig, r: Report, ctx: Context) -> None:
    """mediump/lowp of WebGL shaders and the GPU 2D canvas on SwiftShader."""
    precision, status, field = shader_precision(env), r.params.get("shader_precision"), "environment.shader_precision"
    if precision is None or "webgl" in env.host_classes:  # Device Lab: SwiftShader's own precision, no class
        return
    if status == UNSUPPORTED and gpu.backend_for(env, ctx.gpu_baseline) != "swiftshader":
        r.add(
            "info",
            "shader_precision_host_gpu",
            f"mediump/lowp {precision}: only SwiftShader computes them as the profile's GPU class; this host's GPU "
            "computes them at its own precision (WebGL backend swiftshader would apply it)",
            field,
        )
    elif status == UNSUPPORTED:
        feature = "swiftshader_fp16" if precision == "fp16" else "angle_precision_highp"
        r.add(
            "warning",
            "shader_precision_unsupported",
            f"mediump/lowp {precision} needs an LDS build with patch 0024 (feature {feature}); SwiftShader reports "
            "them as binary16 and computes them in fp32",
            field,
        )
    elif precision == "fp16":
        r.add(
            "info",
            "shader_precision_fp16",
            "mediump and lowp compute in binary16 on SwiftShader (patch 0024), as on mobile GPUs: WebGL shaders; "
            + _canvas_2d(env, r),
            field,
        )
    else:
        r.add(
            "info",
            "shader_precision_highp",
            "mediump and lowp compute and are reported as highp on SwiftShader, as on desktop and Apple GPUs (stock "
            "--disable-angle-features=enablePrecisionQualifiers, patch 0024)",
            field,
        )


def _webgl_render(env: BrowserEnvironmentConfig, r: Report, ctx: Context) -> None:
    """WebGL drawing on SwiftShader as the profile's GPU class."""
    from lds.runtime.browser.emulation import webgl_render

    status, field, render = r.params.get("webgl_render"), "environment.webgl_render", webgl_render(env)
    if status == UNSUPPORTED and gpu.backend_for(env, ctx.gpu_baseline) != "swiftshader":
        r.add(
            "info",
            "webgl_render_host_gpu",
            "webgl_render applies to SwiftShader only: this host's GPU dithers, filters and computes its own way "
            "(WebGL backend swiftshader would apply it)",
            field,
        )
        return
    if status == UNSUPPORTED:
        r.add(
            "warning",
            "webgl_render_unsupported",
            "SwiftShader filters with fp32 weights and computes sin, cos and acos with errors of 2^-12.6 and 2^-14, "
            "unlike any GPU: an LDS build with patch 0027 (feature swiftshader_render) draws them as a GPU does",
            field,
        )
    if status != PATCHED:
        return
    how = []
    if render.filter_bits:
        how.append(f"linear filtering with {render.filter_bits}-bit weights"
                   + (" (truncated)" if render.filter_floor else ""))  # fmt: skip
    if render.math:
        how.append("sin, cos, tan and acos with a GPU's few-ulp errors")
    if render.dither:
        how.append("RGB565, RGBA4 and RGB5_A1 targets dithered as ANGLE does on Android (stock emulateDithering)")
    if how:
        r.add(
            "info",
            "webgl_render",
            "SwiftShader draws as a GPU (patch 0027): " + "; ".join(how) + ". The class's traits, not the device's own "
            "pixels: a page's WebGL image hash stays SwiftShader's",
            field,
        )


def _swiftshader_extensions(env: BrowserEnvironmentConfig, r: Report, ctx: Context) -> None:
    """The profile's extensions SwiftShader shows only in patch 0025's ext mode or with the stock parallel-compile
    switch, and those it cannot show."""
    caps, patched = env.webgl_caps, set((ctx.build_patch or {}).get("features", []))
    if not caps or gpu.backend_for(env, ctx.gpu_baseline) != "swiftshader":
        return
    ext, parallel = gpu.gained_extensions(caps, "swiftshader_ext"), gpu.gained_extensions(caps, "swiftshader_parallel")
    if ext and "swiftshader_ext" not in patched:
        r.add(
            "warning",
            "webgl_extensions_unsupported",
            f"{', '.join(ext)} need an LDS build with patch 0025 (feature swiftshader_ext): SwiftShader lacks them, "
            "so pages do not get them",
            "environment.webgl_caps",
        )
    elif ext or parallel:
        how = [f"{', '.join(ext)}: SwiftShader's own implementation (patch 0025, --lds-swiftshader=ext)"] if ext else []
        if parallel:
            how.append("KHR_parallel_shader_compile: ANGLE's parallel compile (stock enableParallelCompileAndLink)")
        r.add("info", "webgl_extensions_swiftshader", "; ".join(how), "environment.webgl_caps")
    ident = env.webgl_identity
    # masked: a Mac profile's bucket is Apple's (gpu.bucket_for)
    masked_apple = bool(ident and ident.mode == "masked" and gpu.mac_profile(env))
    renderer = gpu.table()["apple"]["strings"][1] if masked_apple else ident.unmasked_renderer if ident else None
    if gpu.PVRTC in {*(caps.ext1 or ()), *(caps.ext2 or ())} and not gpu.pvrtc_decoded(renderer, patched):
        r.add(
            "warning",
            "webgl_pvrtc_unsupported",
            "WEBGL_compressed_texture_pvrtc: neither SwiftShader nor ANGLE's Vulkan backend decodes PVRTC, so pages "
            "do not get it (an LDS build with patch 0081, feature angle_pvrtc, decodes it for an Apple GPU identity)",
            "environment.webgl_caps",
        )


# patch 0006 with webgl_identity_caveat: a reported GPU on SwiftShader is not a "major performance caveat"
CAVEAT_SUCCEEDS = (
    "; failIfMajorPerformanceCaveat succeeds although rendering is software (webgl_identity_caveat), so a page that "
    "asks for a GPU gets a context"
)


def _bucket(env: BrowserEnvironmentConfig, r: Report, patched: set[str], baseline: dict[str, Any] | None) -> None:
    """GPU identity masked: the strings, GPUAdapterInfo, limits and extensions of this machine's bucket."""
    webgl = gpu.backend_for(env, baseline)
    os_name = gpu.bucket_os(env)
    bucket, why = gpu.bucket_for(webgl, baseline, os_name)
    if bucket is None:
        if webgl != "disabled" and os_name != gpu.host_os() and why != gpu.NOT_CHECKED:  # never a host string
            msg = NO_BUCKET.format(os=os_name, why=why, host=gpu.host_os())
            r.add("error", "webgl_identity_no_bucket", f"{msg}; {NO_BUCKET_HINT.format(os=os_name)}",
                  "environment.webgl_identity")  # fmt: skip
        elif webgl != "disabled":
            r.add(
                "warning" if baseline and "gpu.hardware" in baseline else "info",  # not checked yet: it runs at start
                "webgl_identity_no_bucket",
                f"GPU identity masked (generalised) has no bucket here: {why}. Until it has, WEBGL_debug_renderer_info "
                "is removed, which few Chrome users have"
                + ("; WebGPU's GPUAdapterInfo strings are empty" if "webgpu_adapter_masked" in patched else ""),
                "environment.webgl_identity",
            )
        return
    vendor, renderer = bucket["strings"]
    software = webgl == "swiftshader" or (baseline or {}).get("gpu.hardware") is False  # any bucket on SwiftShader
    r.add(
        "info",
        "webgl_identity_bucket",
        f"GPU identity masked (generalised): pages read {vendor} / {renderer} and GPUAdapterInfo "
        f"{bucket['webgpu']['vendor']}/{bucket['webgpu']['architecture']} ({bucket['label']}), the same for every "
        "LDS profile of this bucket; WEBGL_debug_renderer_info is offered as in Chrome"
        + (
            "; WebGL limits and extensions are the bucket's, applied by lowering (a machine below them shows its own)"
            if "webgl_caps" in patched
            else ""
        )
        + (
            ". This is software rendering: rendering, shader precision and what SwiftShader lacks stay SwiftShader's, "
            "which a page that measures rendering can notice"
            + (f" (below the bucket's: {', '.join(low)})" if (low := gpu.above_swiftshader(bucket, patched)) else "")
            + (CAVEAT_SUCCEEDS if "webgl_identity_caveat" in patched else "")
            if software
            else ". Rendering and shader precision stay this machine's GPU, which a page that renders can compare"
        ),
        "environment.webgl_identity",
    )
    if "webgl_caps" not in patched:
        r.add(
            "warning",
            "webgl_bucket_caps_unsupported",
            "this build lacks webgl_caps (patch 0005): WebGL limits and extensions stay this machine's, not the "
            "bucket's",
            "environment.webgl_identity",
        )
    if "webgl_identity_debug_shaders" not in patched:
        r.add(
            "warning",
            "webgl_debug_shaders_hidden",
            "WEBGL_debug_shaders is not offered with reported strings on this build (it lacks the feature "
            "webgl_identity_debug_shaders), while Chrome offers it: a page can notice the missing extension",
            "environment.webgl_identity",
        )


def _translated_shader(env: BrowserEnvironmentConfig, r: Report, patched: set[str], software: bool) -> None:
    """WEBGL_debug_shaders with a device's GPU strings: its backend's language by patch 0026, the
    session's own where that is its backend, else hidden."""
    renderer = env.webgl_identity.unmasked_renderer if env.webgl_identity else None
    if not renderer or "webgl_identity_debug_shaders" not in patched:
        return
    lang = gpu.shader_language(renderer)
    how = gpu.translated_shader(renderer, "swiftshader" if software else "gpu", patched)
    names = {"hlsl": "HLSL (Direct3D 11)", "msl": "MSL (Metal)", "essl": "ESSL (OpenGL ES)", "spirv": "SPIR-V (Vulkan)",
             "glsl": "desktop GLSL"}  # fmt: skip
    if how == "output":
        r.add(
            "info",
            "webgl_translated_shader",
            f"getTranslatedShaderSource returns {names[str(lang)]} as Chrome on that backend: ANGLE's own translator "
            f"for it with that backend's options ({gpu.shader_output(renderer)}, patch 0026); rendering stays on "
            "this host's backend",
            "environment.webgl_identity",
        )
    elif how == "own":
        r.add(
            "info",
            "webgl_translated_shader",
            "getTranslatedShaderSource returns SwiftShader's SPIR-V: ANGLE's Vulkan backend, the device's own",
            "environment.webgl_identity",
        )
    else:
        why = (
            f"{names[str(lang)]} needs an LDS build with patch 0026 (feature angle_shader_output)"
            if lang in gpu.TRANSLATED
            else f"LDS translates to HLSL, MSL and ESSL only; {names.get(str(lang), 'this renderer')}'s output would "
            "name this host's backend"
        )
        r.add(
            "warning",
            "webgl_debug_shaders_hidden",
            f"WEBGL_debug_shaders is not offered with this renderer: {why}; Chrome offers it, so a page can notice "
            "the missing extension",
            "environment.webgl_identity",
        )


RASTER_ARCH = {
    "arm64": "an arm64 device's CPU raster: Skia's NEON code paths (raster pipeline, blitters, bilinear sampling, "
    "premultiplying) compute bit for bit as on AArch64, here on x86-64; the canvases Chromium draws on this host's GPU "
    "(WebGL gpu: every canvas a page does not read often) are not CPU raster",
    "x64-ml3": "the x86-64-v3 (AVX2, FMA) code paths of most Windows, Linux and Intel Mac computers, also on a CPU "
    "with AVX-512; their reciprocal estimates (RCPPS, RSQRTPS: color-dodge, color-burn, hue, saturation, color and "
    "luminosity blending, perspective) are this CPU vendor's",
    "x64-ml4": "the x86-64-v4 (AVX-512) code paths",
}
LIBM = {"bionic": "Android's sin, cos and sincos (bionic's FreeBSD code) for the whole browser: canvas rotate() and "
        "ellipse rotation, DOMMatrix, CSS transforms; sinf, cosf and sincosf (Skia's arcs) are glibc's FMA variants, "
        "equal to bionic's for every finite float",
        "cr": "CORE-MATH's correctly rounded log10f, log2f, powf and exp2f for the whole browser, the float functions "
        "whose last bit reaches WebAudio's output, as a stand-in for Apple's libm (correctly rounded but for "
        "511, 604 and about 2 million of the 2^32 inputs of log10f, log2f and exp10f): plausible; sin, cos and the "
        "doubles stay glibc's"}  # fmt: skip


AUDIO_ARCH = {
    "arm64": "an arm64 device's WebAudio: Blink's NEON branches (vector_math, oscillator, PeriodicWave, WaveShaper, "
    "Delay, AudioParam) and RustFFT's NEON planner compute bit for bit as on AArch64, here on x86-64, for "
    "OfflineAudioContext, AnalyserNode and the output; with bionic's libm an Android device's values",
    "arm64-apple": "an Apple Silicon Mac's WebAudio: arm64's NEON branches and RustFFT's NEON planner (Chrome on a Mac "
    "runs them too) with the Mac's Biquad, a filter without automation recursing in double precision as vDSP_deq22D "
    "documents it; vDSP's Conv, Vsvesq and Zvmul (the convolver) sum in an order Apple does not publish and stay "
    "NEON's, so the output is plausible, not a Mac's",
    "x64-avx": "the x86-64 WebAudio code paths with AVX (vector_math's AVX kernels, RustFFT's AVX planner) of Windows, "
    "Linux and Intel Mac computers, whatever this CPU's level; the C library's exp, log and pow stay glibc's",
    "x64-sse41": "the x86-64 WebAudio code paths without AVX (vector_math's SSE kernels, RustFFT's SSE4.1 planner)",
}


VENDOR_NAMES = {"intel": "Intel's", "amd": "AMD's"}


def _vendor_applied(env: BrowserEnvironmentConfig, r: Report) -> bool:
    """The profile's x86 reciprocal estimates are a vendor's (patch 0071), not this host CPU's."""
    return raster_vendor(env) is not None and r.params.get("raster_vendor") == PATCHED


def _device_class(env: BrowserEnvironmentConfig, r: Report, patched: set[str]) -> None:
    """The CPU raster code paths (patch 0031), C library (patch 0032) and WebAudio code paths (patch 0034) of the
    identity's device class."""
    lib, aa = libm(env), audio_arch(env)
    for key, value, feature, needs, what in (
        ("raster_arch", raster_arch(env), "raster_arch", raster_cpu(patched), RASTER_ARCH),
        ("libm", lib, LIBM_FEATURE.get(lib or ""), LIBM_CPU, LIBM),
        ("audio_arch", aa, AUDIO_FEATURE.get(aa or "", "audio_arch"), AUDIO_CPU, AUDIO_ARCH),
    ):
        how, fld = r.params.get(key), f"environment.{key}"
        if value is None or how is None or key.partition("_")[0] in env.host_classes:  # a host class: no switch
            continue
        host = {
            "raster_arch": "canvas drawn on the CPU shows this host's code paths",
            "libm": "pages get glibc's",
            "audio_arch": "WebAudio output shows this host's code paths",
        }[key]
        if how == PATCHED:
            note = what[value]
            if key == "raster_arch" and value == "x64-ml3" and _vendor_applied(env, r):
                vendor = VENDOR_NAMES[raster_vendor(env) or ""]
                note = note.replace("are this CPU vendor's", f"are {vendor} (patch 0071)")
            r.add("info", key, f"--lds-{key.replace('_', '-')}={value}: {note}", fld)
        elif how == UNAVAILABLE:
            missing = ", ".join(cpu_missing(value, needs))
            if key == "raster_arch":  # the launch still draws the 2D canvas on the CPU
                host = "a 2D canvas drawn on the CPU is drawn in this host's code paths, not the class's"
            r.add("warning", f"{key}_unavailable", f"{value} needs {missing}, which this host's CPU lacks: {host}", fld)
        else:
            r.add("warning", f"{key}_unsupported", f"this build lacks {feature}: {host}", fld)


def _raster_vendor(env: BrowserEnvironmentConfig, r: Report) -> None:
    """A vendor's x86 reciprocal estimates the build cannot apply (patch 0071)."""
    if (vendor := raster_vendor(env)) and r.params.get("raster_vendor") == UNSUPPORTED:
        r.add(
            "warning",
            "raster_vendor_unsupported",
            f"this build lacks raster_vendor: canvas blending on x86-64 code paths and the Opus encoder use this host "
            f"CPU's reciprocal estimates, not {VENDOR_NAMES[vendor]}",
            "environment.raster_vendor",
        )


DEFAULT_NAN = (
    "--lds-arm-default-nan: float typed arrays and DataViews store ARM's default NaN (sign bit clear) where this x86 "
    "host's arithmetic made its own, in pages and workers and in every V8 tier, so a page's architecture byte reads "
    "127 as on an ARM device; WebAssembly's own float stores and a NaN whose sign a page set itself are not changed"
)


def _default_nan(env: BrowserEnvironmentConfig, r: Report) -> None:
    """The default NaN of the identity's CPU (patch 0036)."""
    how = r.params.get("default_nan")
    if how == PATCHED:
        r.add("info", "default_nan", DEFAULT_NAN, "environment.default_nan")
    elif how == UNSUPPORTED:
        r.add(
            "warning",
            "default_nan_unsupported",
            "this build lacks default_nan: float typed arrays store this x86 host's default NaN (sign bit set), "
            "a page's architecture byte reads 255 where an ARM device gives 127",
            "environment.default_nan",
        )


def _font_platform(env: BrowserEnvironmentConfig, r: Report, patched: set[str]) -> None:
    """Text as Chrome on the identity's OS renders and measures it (patch 0033)."""
    from lds.runtime.browser.emulation import FONT_PLATFORM_TEXT

    if env.font_render == "system":  # Device Lab: this host's native text stack (environment.font_render)
        r.add("info", "font_render", "text in this host's own text stack, not the presented OS's parameters",
              "environment.font_render")  # fmt: skip
        return
    if not (fp := font_platform(env)):
        return
    if "font_platform" in patched:
        r.add(
            "info", "font_platform", f"--lds-font-platform={fp}: {FONT_PLATFORM_TEXT[fp]}", "environment.font_platform"
        )
    else:
        r.add(
            "warning",
            "font_platform_unsupported",
            "this build lacks font_platform: text keeps this host's fontconfig parameters and Linux's metric rules",
            "environment.font_platform",
        )


def _api_platform(env: BrowserEnvironmentConfig, r: Report) -> None:
    """What the presented OS's web API set needs that this build lacks."""
    os_name = api_platform(env)
    if os_name is None or r.params["api_platform"] == PATCHED:
        return
    if r.params["api_platform"] == UNSUPPORTED:
        r.add(
            "warning",
            "api_platform_unsupported",
            f"this build's lds-build.json has no blink_features table: pages see the web API set of Chrome on Linux, "
            f"not on {os_name} (e.g. Web Share, Web Bluetooth, Local Font Access)",
            "browser_build_id",
        )
    else:
        r.add(
            "warning",
            "api_platform_partial",
            f"the web API set of Chrome on {os_name} is applied without its answers: the build lacks patch 0040 "
            "(feature api_platform), so Web Share, Digital Goods and WebNFC stay off and Bluetooth and contacts answer "
            "as on Linux",
            "browser_build_id",
        )


SCREEN_WINDOW_WHAT = {
    "screen_avail": "screen.availLeft/Top/Width/Height stay the whole screen",
    "screen_label": "ScreenDetailed.label and isInternal stay this host's",
    "mobile_window": "outerWidth/outerHeight stay the viewport, not the phone's screen",
    "browser_controls": "lvh equals svh (no toolbar above the page)",
    "viewport_pixels": "the viewport is whole CSS pixels: visualViewport and a page's layout width miss the device's "
    "fraction (1079 px for 1080)",
    "virtual_keyboard": "tapping an editable shrinks no visual viewport",
    "orientation_lock": "screen.orientation.lock() rejects NotSupportedError, as on a desktop",
    "touch_input": "the mouse (X display, live view, DevTools) stays a mouse: hover and mousemove reach the page",
    "soft_keyboard": "typed keys keep their keyCode, no 229 and no composition",
    "keyboard_layout": "navigator.keyboard.getLayoutMap() is this host's layout",
}


def _screen_window(env: BrowserEnvironmentConfig, r: Report) -> None:
    """What the profile's screen, window, inputs and keyboard need that this build lacks."""
    missing = [k for k in SCREEN_WINDOW_WHAT if r.params.get(k) == UNSUPPORTED]
    if missing:
        r.add(
            "warning",
            "screen_window_unsupported",
            "this build lacks LDS patches 0041-0043 for parts of the profile: "
            + "; ".join(SCREEN_WINDOW_WHAT[k] for k in missing),
            "browser_build_id",
        )
    if host_os() == "linux" and (w := emulation.desktop_window(env)) and min(w.x, w.y) < 0:
        r.add("warning", "window_outside_x_screen", "the window is left of or above the primary screen, which an X "
              "screen cannot hold (it starts at 0,0): pages here see it at 0,0 and 0x0, smaller than their view; a "
              "Windows or macOS host places it", "environment.window")  # fmt: skip


# what a page would read from this build's CDM where Google's Chrome is VMP-signed
WIDEVINE_VMP = (
    "Google's own Chrome on Windows and macOS is VMP-signed, so its CDM's license requests (a page reads them from "
    "generateRequest()) carry VMP data; this build's carry none, which a page that reads them takes "
    "for another browser"
)
PROTECTED_BLOCKED = (
    "protected content blocked (the default): Chrome's own setting \"Don't allow sites to use content "
    'protection services" (pref webkit.webprefs.encrypted_media_enabled false; Android Chrome\'s "Protected content: '
    'Blocked" shows pages the same): requestMediaKeySystemAccess rejects Widevine and every key system but Clear '
    'Key with NotSupportedError "Unsupported keySystem or supportedConfigurations.", MediaCapabilities.decodingInfo '
    "with one answers supported false, no page reaches the CDM; Clear Key plays; DRM video (Netflix, Spotify, "
    "Disney+) does not. enable_widevine true allows it"
)


def _build_options(env: BrowserEnvironmentConfig, r: Report, patched: set[str]) -> None:
    """Frame rate limit, Widevine and where the profile's identifying switches go."""
    from lds.runtime.browser.emulation import FILE_SWITCHES, NATIVE_FEATURES, native_flags

    if env.max_fps and r.params["max_fps"] == PATCHED:
        r.add(
            "info",
            "max_fps",
            f"at most {env.max_fps} frames per second (painting and requestAnimationFrame); it only lowers: a host "
            "display that draws slower keeps its own rate",
            "environment.max_fps",
        )
    if r.params["enable_widevine"] == UNSUPPORTED:
        r.add("error", "widevine_unsupported", WIDEVINE_UNSUPPORTED, "environment.enable_widevine")
    elif env.enable_widevine:
        r.add(
            "info",
            "widevine_on",
            "protected content allowed (Widevine): Chromium's component updater downloads Google's CDM into the "
            "profile through the profile's network (it needs Google's update service; disable_background_networking "
            "leaves component updates on for it); on Linux the CDM loads from the next start, so the first start has "
            "no Widevine; Linux's CDM names Linux in every license request"
            + (f"; {WIDEVINE_VMP}" if chrome_ranges.target_os(env) in ("windows", "macos") else ""),
            "environment.enable_widevine",
        )
    else:
        r.add(
            "info",
            "widevine_off",
            PROTECTED_BLOCKED
            + (
                "; the Widevine component stays, as in a Chrome whose user blocked it"
                if patched >= WIDEVINE
                else "; this build has no Widevine CDM (args.gn enable_widevine = false)"
                if "widevine" not in patched
                else ""
            ),
            "environment.enable_widevine",
        )
    _device_class(env, r, patched)
    _raster_vendor(env, r)
    _default_nan(env, r)
    _font_platform(env, r, patched)
    flags = native_flags(env, frozenset(patched) & NATIVE_FEATURES)
    secret = [n for n in FILE_SWITCHES if any(f.startswith(f"--{n}=") for f in flags)]
    if secret and "switches_file" in patched:
        r.add(
            "info",
            "switches_file",
            f"{', '.join(secret)} reach Chromium through a 0600 file of the run (--lds-switches-file, deleted at "
            "stop), not its command line",
        )
    elif secret:
        r.add(
            "info",
            "switches_on_command_line",
            f"{', '.join(secret)} are on Chromium's command line, which every local user can read in "
            "/proc/<pid>/cmdline; a build with the feature switches_file reads them from a 0600 file instead",
        )


# The surfaces a platform mode computes as the device class does: the profile's noise lies
# over that output, the same on any x86-64 host with this build and font set.
NOISE_MODES = (
    ("raster_arch", "canvas drawn on the CPU (--lds-raster-arch)"),
    ("audio_arch", "offline audio (--lds-audio-arch)"),
    ("font_platform", "text parameters (--lds-font-platform)"),
)


def _noise_base(
    env: BrowserEnvironmentConfig, r: Report, patched: set[str], baseline: dict[str, Any] | None = None
) -> None:
    """What the profile's static noise lies over: the device class's output where a platform mode covers the surface
    with accuracy class, this build's code paths where it is only plausible (r.accuracy), this host's own elsewhere."""
    modes = {key: what for key, what in NOISE_MODES if r.params.get(key) == PATCHED}
    if "raster_arch" in modes and raster_arch(env) == "x64-ml3" and not _vendor_applied(env, r):  # RCPPS: the CPU's
        modes["raster_arch"] += " but its reciprocal estimates, this CPU vendor's"
    over = [what for key, what in modes.items() if r.accuracy.get(key) == "class"]
    loose = [what for key, what in modes.items() if r.accuracy.get(key) != "class"]
    host = [what for key, what in NOISE_MODES if r.params.get(key) in (UNSUPPORTED, UNAVAILABLE)]
    # a raster class off this host's GPU (or portable_rendering) draws every 2D canvas on the CPU, under the modes above
    # (as Chromium by itself does without a GPU)
    gpuless = (baseline or {}).get("gpu.hardware") is False
    on_gpu = not gpuless and gpu_canvas(env.model_copy(update={"webgl": gpu.backend_for(env, baseline)}))
    cpu = env.portable_rendering or gpuless or (r.params.get("raster_arch") in (PATCHED, UNAVAILABLE) and not on_gpu)
    canvas = (
        "every 2D canvas is drawn on the CPU (portable_rendering); WebGL"
        if env.portable_rendering
        else "WebGL"
        if cpu
        else "the 2D canvas, drawn on this host's GPU, and WebGL"
        if on_gpu
        else "the 2D canvas, drawn on the GPU (its raster left to this host), and WebGL"
    )
    # bionic's whole libm (patches 0032, 0035) replaces this host's; without it canvas and WebAudio call glibc's
    bionic = libm(env) == "bionic" and r.params.get("libm") == PATCHED and "libm_bionic_math" in patched
    said = []
    if over:
        said.append(
            f"the noise lies over the device class's output for {', '.join(over)}: those exports are this profile's "
            + (
                "on any x86-64 host with this build and font set"
                if bionic
                else "on another x86-64 host only with this build, font set and the same C library (sin, cos and the "
                "rest of libm are this host's: glibc on Linux, the Universal CRT on Windows)"
            )
        )
    if loose:
        said.append(
            f"over {', '.join(loose)}, it lies over this build's code paths with this host's libm, plausible and not "
            "the device class's output (the device OS's own vDSP, libm, CoreGraphics, CoreText or DirectWrite do not "
            "run here)"
        )
    if said:
        r.add(
            "info",
            "noise_over_class",
            f"{'; '.join(said)}; {canvas} (SwiftShader or this GPU) and the colour conversion of images (skcms) stay "
            "this host's, as the noise over them",
            "environment.noise",
        )
    if host:
        r.add(
            "warning",
            "noise_over_host",
            f"the noise lies over this host's own {', '.join(host)}: this build or CPU lacks the device class's code "
            "paths, so another machine gives this profile other exports",
            "environment.noise",
        )


def _core_fonts(env: BrowserEnvironmentConfig, r: Report, ctx: Context) -> None:
    """Host-aware: a Windows or Mac identity whose core fonts a canvas font check would not all find here,
    from the families the manager looked up (Context.font_families): its set, else its OS's preset."""
    from lds.services import font_presets  # not at the top: it imports lds.devicelab
    from lds.services.chrome_ranges import target_os

    os_name = target_os(env)
    if ctx.font_families is None or os_name not in font_presets.CORE_FONTS:
        return
    preset = font_presets.identity_fonts(env)  # None: this host's own OS, whose own fonts the profile shows
    if not env.fonts and preset is None:
        return
    families = env.fonts.families if env.fonts else preset.families if preset else []
    if gap := font_presets.core_font_gap(os_name, families, ctx.font_families):
        message, hint = font_presets.core_fonts_issue(os_name, gap, "this host or its font library")
        r.add("warning", "core_fonts", f"{message}; {hint}", "environment.fonts")


def _identity_and_noise(
    env: BrowserEnvironmentConfig, r: Report, host: str, patched: set[str], baseline: dict[str, Any] | None = None
) -> None:
    ident = env.webgl_identity
    if env.noise == "profile" and r.params["noise"] == UNSUPPORTED:
        r.add("error", "noise_unsupported", NOISE_UNSUPPORTED, "environment.noise")
    elif env.noise == "profile" and not env.noise_seed:
        r.add("error", "noise_seed_missing", "profile noise needs the profile's noise seed", "environment.noise_seed")
    elif env.noise == "profile":
        readback = (
            "getImageData of a 2D canvas too, and "
            + (
                "a 2D canvas used as a WebGL texture, an ImageBitmap, a WebGPU copy or a VideoFrame (patch 0079); "
                + (
                    "a WebGL canvas's reads take the same 2D rule, so it reads alike drawn into a 2D canvas (0101); "
                    if "noise_readback_webgl" in patched
                    else ""
                )
                + "what a page renders into its own WebGL framebuffers stays exact"
                if "noise_source_snapshot" in patched
                else "WebGL readPixels from framebuffer objects stays exact, also of a 2D canvas uploaded as a "
                "texture (an LDS build with noise_source_snapshot, patch 0079, noises that source)"
            )
            if env.noise_readback
            else "getImageData stays exact, so a page that exports a canvas, decodes it into another and compares "
            "getImageData of the two sees the noise: noise_readback avoids it"
        )
        r.add(
            "info",
            "noise_profile",
            "canvas/WebGL exports and offline audio carry this profile's static noise (the same on every site and "
            f"session); {readback}; {low_bits_note(patched)}",
            "environment.noise",
        )
        _noise_base(env, r, patched, baseline)
    if r.params.get("noise_readback") == UNSUPPORTED:
        r.add("error", "noise_readback_unsupported", READBACK_UNSUPPORTED, "environment.noise_readback")
    elif r.params.get("noise_readback") == PATCHED:
        # info: on by default for a new profile, a default the user did not choose is not a warning
        r.add("info", "noise_readback_seen", READBACK_SEEN, "environment.noise_readback")
    if ident is None or ident.mode == "host":
        return
    if r.params["webgl_identity"] == UNSUPPORTED:
        r.add("error", "webgl_identity_unsupported", IDENTITY_UNSUPPORTED, "environment.webgl_identity")
        return
    if ident.mode == "masked":
        _bucket(env, r, patched, baseline)
        return
    software = gpu.backend_for(env, baseline) == "swiftshader"
    r.add(
        "info",
        "webgl_identity_reported",
        "the GPU strings are reported values only: rendering, extensions, limits and precision stay "
        + (
            "SwiftShader's (software rendering), which a page that renders can tell"
            + (CAVEAT_SUCCEEDS if "webgl_identity_caveat" in patched else "")
            if software
            else "this machine's GPU, which a page that renders can tell"
        ),
        "environment.webgl_identity",
    )
    _translated_shader(env, r, patched, software)
    if ident.vendor not in (None, "WebKit") or ident.renderer not in (None, "WebKit WebGL"):
        r.add(
            "warning",
            "webgl_identity_not_chrome",
            "every Chrome reports VENDOR 'WebKit' and RENDERER 'WebKit WebGL'; other values show a modified "
            "browser (leave them empty)",
            "environment.webgl_identity",
        )
    from lds.diagnostics.service import WEBGL_OS_MARKERS
    from lds.services.chrome_ranges import target_os

    os_name = target_os(env) or host  # no OS declared: the profile shows this machine's
    markers = WEBGL_OS_MARKERS.get(os_name or "")
    renderer = ident.unmasked_renderer
    angle = "'ANGLE (...)' with " if os_name in ("windows", "macos", "linux", "chromeos") else ""  # desktop Chrome
    fits = renderer and renderer.startswith("ANGLE (" if angle else "") and any(m in renderer for m in markers or ())
    if markers and renderer and not fits:
        r.add(
            "warning",
            "webgl_identity_os_mismatch",
            f"the GPU renderer {renderer!r} is not one Chrome on {os_name} reports (expected {angle}"
            f"{', '.join(markers)})",
            "environment.webgl_identity",
        )


def _stun_tiers(env: BrowserEnvironmentConfig, relayed: str) -> str:
    """What the LDS relay does with a page's STUN request (lds.network.udp_relay.StunPlan), by what
    the proxy relays (`relayed`: full, web_ports, none) and the profile's webrtc_no_udp."""
    if env.webrtc_no_udp == "hide":
        return (
            "; webrtc_no_udp hide: a STUN request the proxy does not carry gets no reply (no srflx candidate, "
            "no WebRTC IP for a page)"
        )
    tier3 = (
        "tier 3: the relay answers with the exit IP of the session's exit check and a port of its own (a srflx "
        "candidate on the exit's IP, as through a proxy with UDP; a site that runs its own STUN server can see "
        "that no request reached it)"
    )
    if relayed == "none":
        return f"; a page's STUN request: {tier3}"
    tier2 = (
        "tier 2: through the proxy to a STUN server on 80/443 (Settings → Network, stun_redirect_servers): the real "
        "mapped address, from the address of the server the page asked"
    )
    where = "to another port" if relayed == "web_ports" else "that does not answer through the proxy"
    return f"; a page's STUN request: tier 1 through the proxy; one {where}: {tier2}; then {tier3}"
