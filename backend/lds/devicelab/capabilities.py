"""Capability matrix: what a capture page can read on each platform (static, from the browsers'
APIs) and what this LDS host can apply (computed from its OS, Chromium build features, PulseAudio, fontconfig and the
WebKitGTK backend). GPU identity (patch 0006) is reported strings only; profile noise (patch 0007) is the profile's
own; a WebKit (Safari/iOS) device runs on WebKitGTK (a verify, then an interactive WebKit session), not a browser
profile."""

from __future__ import annotations

from typing import Any

from lds.devicelab.resolve import BUILD_ALT, NO_PATCH, ON_DEVICE, OPTIONAL_PATCHES, PATCH_ALT, REPORTED_ONLY, HostInfo
from lds.platform import cpu_quota, fontconfig
from lds.platform.linux.cgroup import NEEDS
from lds.services import accuracy
from lds.services.consistency import NO_BUILD, low_bits_note

NO_FONT_STACK = "needs fontconfig: Linux, or a Windows or macOS build with Linux's font stack (win-0033, mac-0033)"

PLATFORMS = ("windows", "macos", "linux", "android", "ios")
S, P, U = "supported", "partial", "unavailable"
BIT, CLASS, PLAUSIBLE = "bit_exact", "class", "plausible"  # lds.services.accuracy
NO_DEVICE_MEMORY = "WebKit has no navigator.deviceMemory"


def _row(group: str, values: tuple[str, ...], reasons: dict[str, str] | None = None) -> dict[str, Any]:
    cells = {os: {"status": v, "reason": (reasons or {}).get(os, "")} for os, v in zip(PLATFORMS, values, strict=True)}
    return {"group": group, "platforms": cells}


# Columns: windows, macos, linux, android, ios. "partial" = depends on the browser; the reason says how.
COLLECT = [
    _row(
        "platform: OS, version, architecture",
        (P, P, P, P, P),
        {os: "Chromium browsers only (UA-CH); Safari and Firefox: from the User-Agent only" for os in PLATFORMS[:4]}
        | {"ios": "no User-Agent Client Hints on WebKit: from the User-Agent only"},
    ),
    _row("cpu: logical processors", (S, S, S, S, S)),
    _row(
        "cpu: device memory",
        (P, P, P, P, U),
        {os: "Chromium browsers only" for os in PLATFORMS[:4]} | {"ios": NO_DEVICE_MEMORY},
    ),
    _row("cpu: model", (U, U, U, U, U), dict.fromkeys(PLATFORMS, "no browser API exposes it; user-declared only")),
    _row("gpu: WebGL/WebGL2 parameters, extensions, limits", (S, S, S, S, S)),
    _row(
        "gpu: unmasked vendor/renderer",
        (S, P, S, S, P),
        {"macos": "Safari reports a generic 'Apple GPU'", "ios": "Safari reports a generic 'Apple GPU'"},
    ),
    _row("gpu: WebGPU adapter", (P, P, P, P, P), dict.fromkeys(PLATFORMS, "depends on browser, version and GPU")),
    _row("display: screen, viewport, DPR, color depth", (S, S, S, S, S)),
    _row("display: refresh rate (measured)", (S, S, S, S, S)),
    _row(
        "audio: AudioContext rate, channels, latency",
        (S, P, S, S, P),
        {"macos": "Safari has no outputLatency", "ios": "Safari has no outputLatency"},
    ),
    _row("audio: offline render hash", (S, S, S, S, S)),
    _row(
        "fonts: complete list (Local Font Access)",
        (P, P, P, U, U),
        {
            **{os: "Chromium desktop browsers, after permission" for os in PLATFORMS[:3]},
            "android": "no Local Font Access: probe of candidate families only",
            "ios": "no Local Font Access: probe of candidate families only",
        },
    ),
    _row(
        "render: canvas, text and image encoder hashes, text metrics, Math, NaN sign, audio sums",
        (S, P, S, S, P),
        dict.fromkeys(("macos", "ios"), "Safari encodes no WebP (toDataURL returns a PNG): no WebP hash"),
    ),
    _row(
        "render: the browser's own readout noise (known-answer canvas and audio, Brave's marker)",
        (S, S, S, S, S),
    ),
    _row("browser: languages, timezone, input, preferences", (S, S, S, S, S)),
    _row("capabilities: APIs and codecs", (S, S, S, S, S)),
    _row("benchmarks: CPU, runtime, audio", (S, S, S, S, S)),
    _row(
        "benchmarks: GPU timer queries",
        (P, P, P, P, P),
        dict.fromkeys(PLATFORMS, "EXT_disjoint_timer_query is often disabled: wall time is used then"),
    ),
]


def apply_rows(host: HostInfo) -> list[dict[str, Any]]:
    """What a lab profile can apply on this host, per parameter group."""
    feats = host.features
    wk = host.webkit_features  # the LDS WebKitGTK's optional patches and build features
    fonts_closed = host.chromium_fontconfig  # Linux, or a Windows or macOS build with Linux's font stack
    # a session runs only on a verified LDS build: without one nothing is applied (stock Chromium is not supported)
    build = host.build is not None and not host.build.get("unverified")
    no_build = "" if build else (host.build or {}).get("unverified") or NO_BUILD

    def row(
        group: str, ok: bool | str, mechanism: str, reason: str = "", alternative: str = "", acc: str | None = None
    ) -> dict[str, Any]:
        status = ok if isinstance(ok, str) else "supported" if ok else "unsupported"
        acc = acc if status != "unsupported" and accuracy.working(mechanism) else None  # nothing applied: none
        return {"group": group, "status": status, "mechanism": mechanism, "accuracy": acc, "reason": reason,
                "alternative": alternative}  # fmt: skip

    def patched(*names: str) -> tuple[bool, str]:  # LDS patch switches only: no DevTools fallback
        missing = [n for n in names if n not in feats]
        return not missing, no_build or (f"needs the LDS patch feature {', '.join(missing)}" if missing else "")

    # Chrome snapshots leave the brand lists to the build: without ch_build_grease their Client Hints are UNSUPPORTED
    ua, cores = patched("user_agent", "client_hints", "ch_build_grease", "platform"), patched("hardware_concurrency")
    locale = patched("locale")
    display = patched("screen", "viewport")  # patch 0012
    return [
        row(
            "browser: languages, locale, timezone",
            locale[0],
            "Chromium flags, LDS patches (TZ on Linux)",
            locale[1],
            acc=BIT,
        ),
        row(
            "browser: user agent, Client Hints, platform",
            "partial" if ua[0] else False,
            "NATIVE (LDS patch); navigator.platform EMULATED (LDS patch)",
            ua[1]
            or "Chrome snapshots in full; other Blink browsers (Edge, Brave, Opera) with the UA string and no brand; "
            "Safari/iOS only as strings, the engine stays Blink (see the WebKit row)",
            "test other browsers on the device",
            acc=BIT,
        ),
        row(
            "browser: hardware concurrency",
            cores[0],
            "EMULATED (LDS patch)",
            cores[1]
            or "the reported count; below this host's CPU count the browser is held to as many logical CPUs by "
            "default (at least 3; Linux and Windows) and Web Workers run on them, on macOS on this host's (a page "
            "timing parallel work sees them); SwiftShader's workers take the count with patch 0072",
            BUILD_ALT,
            acc=BIT,
        ),
        row(
            "browser: device memory",
            "device_memory" in feats,
            "EMULATED (LDS patch)",  # a reported value: the memory is the host's
            "" if "device_memory" in feats else "needs the LDS-patched build",
            BUILD_ALT,  # patch 0002, not 0005
            acc=BIT,
        ),
        row(
            "display: screen, viewport, device scale factor",
            display[0],
            "NATIVE (LDS patch), --force-device-scale-factor",
            display[1],
            BUILD_ALT,
            acc=BIT,
        ),
        row(
            "display: color depth (24/30)",
            "color_depth" in feats,
            "NATIVE (LDS patch)",
            "" if "color_depth" in feats else "needs the LDS-patched build",
            BUILD_ALT,  # patch 0002, not 0005
            acc=BIT,
        ),
        row(
            "display: frame rate (refresh rate)",
            bool({"frame_rate", "max_fps"} & feats),
            "NATIVE (LDS patch)",
            "the device's rate exactly (patch 0049)"
            if "frame_rate" in feats
            else "only lowers (patch 0016)"
            if "max_fps" in feats
            else "needs the LDS patch feature frame_rate",
            BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "browser: web API set of the platform, and its answers where Linux has none",
            ("api_platform" in feats) if isinstance((host.build or {}).get("blink_features"), dict) else False,
            "stock --enable/--disable-blink-features; answers NATIVE (LDS patch)",
            no_build
            or (
                "the build's runtime_enabled_features.json5 per platform (Android, macOS, Windows, ChromeOS); Web "
                "Share, Bluetooth, contacts, NFC and Digital Goods answer as a dismissed sheet or chooser"
                + (
                    "; Android's chooser-only date and time fields, the calendar popup for its dialog"
                    if "android_date_chooser" in feats
                    else ""
                )
                if "api_platform" in feats
                else "needs the LDS patch feature api_platform (patch 0040)"
                if isinstance((host.build or {}).get("blink_features"), dict)
                else "this build's lds-build.json has no blink_features table: rebuild it with build.sh"
            ),
            BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "display: available area, window, screen label, fullscreen, popups",
            patched("screen_avail", "screen_label", "fullscreen_viewport", "popup_viewport")[0],
            "NATIVE (LDS patch), --window-size/--window-position",
            patched("screen_avail", "screen_label", "fullscreen_viewport", "popup_viewport")[1]
            or "the captured area, window position and size, label; screenX/screenY of desktop mouse events stay "
            "this host's window frame",
            BUILD_ALT,
            acc=BIT,
        ),
        row(
            "display: a phone's window, toolbar, on-screen keyboard, orientation lock",
            patched("mobile_window", "browser_controls", "virtual_keyboard", "orientation_lock")[0],
            "NATIVE (LDS patch)",
            patched("mobile_window", "browser_controls", "virtual_keyboard", "orientation_lock")[1]
            or "Chrome on Android's: the window is the screen, a 56 px toolbar at the page's top (scrolling does not "
            "hide it), Gboard's class height, fullscreen-only locks that turn the screen; no safe area",
            BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "browser: pointer and hover, a phone's touches and keyboard, keyboard layout",
            patched("touch_input", "soft_keyboard", "keyboard_layout")[0],
            "stock --blink-settings; touches and keys NATIVE (LDS patch)",
            patched("touch_input", "soft_keyboard", "keyboard_layout")[1]
            or "the mouse of the X display, live view and DevTools is a finger on a phone (no hover); typing into an "
            "editable gives Android keyboard events (keyCode 229, composition)",
            BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "browser: motion sensors, battery, network link",
            patched("sensors", "battery_status", "connection")[0],
            "NATIVE (LDS patch)",
            patched("sensors", "battery_status", "connection")[1]
            or "a phone lying at rest (synthetic readings) or a desktop's none; the device's battery level and state, "
            "discharging at a class rate; navigator.connection type and downlinkMax; this host's never read",
            BUILD_ALT,
            acc=PLAUSIBLE,
        ),
        row(
            "browser: camera facing, speech voices, speech recognition, WebAuthn answers",
            patched("camera_facing", "speech_voices", "speech_recognition", "webauthn_answers")[0],
            "NATIVE (LDS patch)",
            patched("camera_facing", "speech_voices", "speech_recognition", "webauthn_answers")[1]
            or "front or back by camera name; the captured voices in order (speak() silent); recognition ends with "
            "no-speech; the captured UVPAA, conditional mediation and client capabilities. Camera and microphone "
            "names come from the base profile's devices, not the capture",
            BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "media devices: only the profile's own cameras",
            patched("video_devices")[0],
            "NATIVE (LDS patch)",
            patched("video_devices")[1]
            or "enumerateDevices() and getUserMedia() see the profile's v4l2loopback or host camera, none without one; "
            "other profiles' cameras and this host's webcams stay hidden",
            BUILD_ALT,
            acc=BIT,
        ),
        row(
            "display: color gamut, dynamic range; CSS system colors",
            patched("display_color", "system_colors")[0],
            "NATIVE (LDS patch)",
            patched("display_color", "system_colors")[1]
            or "the captured gamut and HDR in every media query, the captured system colors of both schemes",
            BUILD_ALT,
            acc=BIT,
        ),
        row(
            "browser: codecs, MediaCapabilities, WebCodecs hardware, Widevine",
            patched("codecs_deny", "media_caps")[0],
            "NATIVE (LDS patch)",
            patched("codecs_deny", "media_caps")[1]
            or "the codecs the device lacks answer no"
            + (" and do not play" if "codecs_deny_decode" in feats else " (a stream of one still plays)")
            + "; its decodingInfo() answers per codec and prefer-hardware "
            "(decoded in software); Widevine per profile from the capture, software robustness only; HEVC through "
            "this build's FFmpeg with patch 0058 (hevc_software)",
            BUILD_ALT,
            acc=PLAUSIBLE,
        ),
        row(
            "browser: editing, scrollbars, wheel, window.chrome, BarcodeDetector, WebXR, heap, ICU data",
            patched("wheel", "window_chrome", "barcode_formats", "webxr", "physical_memory", "icu_android")[0],
            "stock --blink-settings and OverlayScrollbar; the rest NATIVE (LDS patch)",
            patched("wheel", "window_chrome", "barcode_formats", "webxr", "physical_memory", "icu_android")[1]
            or "the platform's editing behaviour and scrollbars, a wheel notch's pixels, Chrome on Android's "
            "window.chrome and ICU data, the device's barcode formats ("
            + ("detect() decodes them with zxing-cpp" if "barcode_decoder" in feats else "detect() finds none")
            + ") and immersive XR modes (no session starts), V8's heap from the device's memory",
            BUILD_ALT,
            acc=PLAUSIBLE,
        ),
        row("webgl: backend (GPU, SwiftShader, off)", build, "Chromium flags", no_build, acc=CLASS),
        row(
            "webgl: extension allow-list, limit clamps, WebGL2 off",
            "webgl_caps" in feats,
            "NATIVE (LDS patch)",
            "" if "webgl_caps" in feats else NO_PATCH,
            PATCH_ALT,
            acc=BIT,
        ),
        row(
            "gpu identity: unmasked vendor/renderer, WebGPU adapter info (host, masked, device)",
            "webgl_identity" in feats,
            "EMULATED (LDS patch)",
            f"{REPORTED_ONLY}; WebGPU features and limits: their own row; masked: the generalised bucket of the "
            "profile's OS (Windows, macOS, Android, iOS; a Linux profile's: this host's GPU class, on SwiftShader the "
            "software bucket): strings, GPUAdapterInfo, WebGL limits and extensions by lowering"
            + ("" if "webgl_identity_debug_shaders" in feats else ", without WEBGL_debug_shaders on this build")
            if "webgl_identity" in feats
            else "needs the LDS-patched build (feature webgl_identity): a profile or lab session with GPU identity "
            "masked or device does not start",
            "" if "webgl_identity" in feats else BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "webgpu: an adapter without a GPU (SwiftShader at Chromium's safe level)",
            "webgpu_software" in feats,
            "NATIVE (LDS patch)",
            "SwiftShader's Vulkan adapter where WebGL renders on SwiftShader; reported as a GPU's for GPU identity "
            "masked or device"
            + (", device subgroup sizes" if "swiftshader_subgroups" in feats else ", 4-lane subgroups")
            + (
                ", device buffer limits with a 1 GiB allocation ceiling"
                if "swiftshader_buffers" in feats
                else ", buffers at most 1 GiB"
            )
            if "webgpu_software" in feats
            else "needs the LDS patch feature webgpu_software: without a GPU Chromium offers no WebGPU adapter",
            "" if "webgpu_software" in feats else BUILD_ALT,  # patch 0028
            acc=CLASS,
        ),
        row(
            "webgpu: feature allow-list, limits by lowering, preferred canvas format",
            "webgpu_caps" in feats,
            "NATIVE (LDS patch)",
            "" if "webgpu_caps" in feats else "needs the LDS patch feature webgpu_caps",
            "" if "webgpu_caps" in feats else BUILD_ALT,  # patch 0028
            acc=BIT,
        ),
        row(
            "webgl: shader precision (reported ranges)",
            "webgl_caps_angle" in feats,
            "NATIVE (LDS patch)",
            "getShaderPrecisionFormat reports the device's ranges at or below this renderer's (patch 0020); the "
            "arithmetic behind them: SwiftShader computes mediump/lowp as the device's class (patch 0024)"
            if "webgl_caps_angle" in feats
            else "needs the LDS patch feature webgl_caps_angle: shader precision is the host GPU's",
            "" if "webgl_caps_angle" in feats else BUILD_ALT,
            acc=BIT,
        ),
        row(
            "webgl: translated shaders in the device's language (HLSL, MSL, ESSL)",
            "angle_shader_output" in feats,
            "EMULATED (LDS patch)",
            "getTranslatedShaderSource with GPU identity device: ANGLE's own translator for the device's backend with "
            "that backend's options; rendering stays on this host's backend"
            if "angle_shader_output" in feats
            else "needs the LDS patch feature angle_shader_output: with a device's D3D11, Metal or OpenGL ES strings "
            "WEBGL_debug_shaders is hidden",
            "" if "angle_shader_output" in feats else BUILD_ALT,  # patch 0026
            acc=CLASS,
        ),
        row(
            "webgl: SwiftShader drawing as a GPU (dithering, filtering weights, transcendental functions)",
            "swiftshader_render" in feats,
            "NATIVE (LDS patch)",
            "the device class's traits from the capture's calibration probes, not its own pixels"
            if "swiftshader_render" in feats
            else "needs the LDS patch feature swiftshader_render: SwiftShader filters with fp32 weights and computes "
            "sin and cos with errors of 2^-12.6",
            "" if "swiftshader_render" in feats else BUILD_ALT,  # patch 0027
            acc=PLAUSIBLE,
        ),
        row(
            "fingerprint: profile noise (device, profile)",
            "profile_noise" in feats,
            "NATIVE (LDS patch)",
            "canvas exports, default-framebuffer readPixels and offline audio carry the profile's static noise; "
            f"getImageData, compute, display and playback stay exact; {low_bits_note(feats)}"
            if "profile_noise" in feats
            else "needs the LDS-patched build (feature profile_noise): a profile or lab session with noise on does not "
            "start",
            "" if "profile_noise" in feats else BUILD_ALT,
            acc=PLAUSIBLE,
        ),
        row(  # privacy noise, not the device's output: plausible, as the noise row
            "fingerprint: profile noise on getImageData (opt-in)",
            "profile_noise_readback" in feats,
            "NATIVE (LDS patch)",
            "with noise profile, getImageData of a 2D canvas returns what the canvas would export (the same static "
            "noise; putImageData of it is not noised again); WebGL readPixels from framebuffer objects stays exact"
            if "profile_noise_readback" in feats
            else "needs the LDS-patched build (feature profile_noise_readback): a profile or lab session with it on "
            "does not start",
            "" if "profile_noise_readback" in feats else BUILD_ALT,
            acc=PLAUSIBLE,
        ),
        row(
            "audio: output sample rate and channels",
            host.audio_output,
            "the engine's silent output of the profile's format (patch 0068)"
            if "audio_live" in feats
            else "profile PulseAudio server",
            "" if host.audio_output else "needs Chromium patch 0068 or PulseAudio on Linux",
            "an LDS build with patch 0068",
            acc=BIT,
        ),
        row(
            "audio: signal processing (the device class's code paths and libm)",
            "partial" if "audio_arch" in feats else False,
            "NATIVE (LDS patch)" if "audio_arch" in feats else "-",
            "WebAudio's code paths and FFT of the device's CPU class (patch 0034) with its OS's libm: Android's arm64 "
            "with bionic is the device's render hash bit for bit, a Mac's arm64 Biquad with CORE-MATH (0056) and "
            "x64-avx (Windows, Linux) are plausible; latency is the device's baseLatency; a session compares the "
            "render hash and compressor sum with the device's"
            if "audio_arch" in feats
            else no_build or "needs the LDS patch feature audio_arch",
            ON_DEVICE,
            acc=CLASS,
        ),
        row(
            "render: canvas, Math, NaN sign (the device class's code paths)",
            "partial" if "raster_arch" in feats else False,
            "NATIVE (LDS patch)" if "raster_arch" in feats else "-",
            "the CPU canvas draws with the raster code paths of the class the capture shows (arm64, x64-ml3, x64-ml4; "
            "patch 0031) and an x86 vendor's reciprocal estimates (0071), Math with Android's bionic (0032, 0035), "
            "typed arrays store ARM's default NaN (0036); text and image encoders stay this engine's: a session "
            "compares them with the device's (APPLIED when equal, else UNSUPPORTED with the reason); values the "
            "device's browser noised (Safari, Brave) are marked and not compared"
            if "raster_arch" in feats
            else no_build or "needs the LDS patch feature raster_arch",
            ON_DEVICE,
            acc=CLASS,
        ),
        row(
            "fonts: per-profile font set",
            fonts_closed and fontconfig.available("fc-list"),
            "per-profile fontconfig",
            "" if fonts_closed else NO_FONT_STACK,
            "upload missing fonts to the font library",
            acc=CLASS,
        ),
        row(
            "fonts: Android's fonts.xml (names, aliases, fallback by language)",
            fonts_closed and fontconfig.available("fc-query"),
            "closed per-profile fontconfig",
            (
                "the character fallback in Skia's own order (patch 0053)"
                if "font_fallback" in feats
                else "the character fallback by fontconfig's rules after fonts.xml (patch 0053 has Skia's order)"
            )
            if fonts_closed
            else NO_FONT_STACK,
            "`lds fonts fetch android` (AOSP's files), or upload the device's /system/fonts (adb pull) to the font "
            "library",
            acc=CLASS,
        ),
        row(
            "text: the OS's rendering parameters and metric rules (Android, macOS, Windows)",
            "font_platform" in feats,
            "NATIVE (LDS patch)" if "font_platform" in feats else "UNSUPPORTED",
            "Android: class; macOS and Windows: plausible (their parameters, not CoreText's or DirectWrite's raster)"
            if "font_platform" in feats
            else no_build or "needs the LDS patch feature font_platform",
            BUILD_ALT,
            acc=CLASS,
        ),
        row(
            "performance: CPU throttling (main thread and workers)",
            "partial" if build else False,
            "LDS patch 0070 (--lds-cpu-throttling)",
            "slows the page's main thread and workers alike, by the CPU time they use; audio, GPU and the compositor "
            "run at host speed; never faster than this host",
            acc=PLAUSIBLE,
        ),
        row(
            "performance: GPU / audio throttling",
            False,
            "-",
            "patch 0070 slows the JavaScript threads, not the audio thread; the GPU process has its own quota",
            ON_DEVICE,
        ),
        row(
            "performance: CPU throttling on WebKit (whole process)",
            "partial" if host.webkit and host.cpu_quota else False,
            f"NATIVE (OS {cpu_quota.MECHANISM})",
            f"a {cpu_quota.MECHANISM} quota on the WebKit runner and its web and network processes (every thread), "
            "calibrated on the control set; not Chromium's main-thread rate; never faster than this host"
            if host.webkit and host.cpu_quota
            else (host.cpu_quota_reason or NEEDS)
            if host.webkit
            else f"no WebKit backend on this host: {host.webkit_reason or 'no LDS-patched WebKitGTK (native/webkit)'}",
            ON_DEVICE,
            acc=PLAUSIBLE,
        ),
        row(
            "network: Safari TLS/HTTP2 fingerprint on WebKit",
            "partial" if host.webkit and host.tls else False,
            "EMULATED (LDS TLS proxy, curl-impersonate model)",
            "every request of a WebKit session goes through a per-session LDS TLS proxy on the session's network: "
            "curl_cffi's model of the snapshot's Safari (JA3/JA4, HTTP/2 settings), not the device's own handshake; "
            "HTTP/2 to WebKit, HTTP/3 with that model to an origin that advertised it where the network carries UDP; "
            "with OS isolation the proxy runs in a network namespace of the session (lds-helper: a tunnel, a proxy "
            "through its gateway there, or offline; none on a direct network); WebRTC's ICE through the session's UDP "
            "relay (mDNS host candidates, the network's exit); checked against the TLS fingerprint echo when one is "
            "set (Settings → Diagnostics)"
            if host.webkit and host.tls
            else (host.tls_reason or "needs the 'tls' extra (curl_cffi, h2)")
            if host.webkit
            else f"no WebKit backend on this host: {host.webkit_reason or 'no LDS-patched WebKitGTK (native/webkit)'}",
            ON_DEVICE,
            acc=CLASS,
        ),
        row(
            "engine: WebKit devices (Safari, iOS) on WebKitGTK",
            "partial" if host.webkit else False,
            "WebKitGTK verify, then an interactive WebKit session",
            "a session verifies its surface on WebKitGTK (the Linux port, not Apple WebKit), then runs as an "
            "interactive WebKit session (no browser profile) for the live view and an agent's input until it stops; "
            "applied: user agent, timezone, screen, its available area, color gamut, dynamic range, orientation and "
            "refresh rate, the window, a phone's viewport and safe area, Safari's event surface (Touch Events only "
            "with touch, GestureEvent, window.orientation, DeviceOrientationEvent with iOS's requestPermission), "
            "integer scales, Safari's generic font families "
            "(WebKitSettings), the font set (a closed fontconfig of the session: no other host font), the audio "
            "output's channel count (the session's own PulseAudio server, a stock WebKitGTK parameter), the "
            "preferred languages, the permission states and a granted geolocation request's position (the session's "
            "exit; stock WebKitGTK APIs); the locale for glibc only when it is installed on this host (locale -a); "
            "only with the LDS WebKitGTK prefix (native/webkit: "
            "its own build, whose Gamepad, speech synthesis, EME, device orientation, orientation events and iOS CSS "
            "stay switched off until a row applies one; WebRTC is on with the session's UDP relay), as engine "
            "parameters (no script injection): "
            "navigator.platform, cores, standalone, audioSession, GPU "
            "identity, profile noise (canvas exports, default-framebuffer readPixels, offline audio"
            + ("" if "webgl_workers" in wk else "; an OffscreenCanvas has no WebGL without patch 0017")
            + ")"
            + (", touch points, pointer and hover (patch 0007)" if "touch" in wk else "")
            + "".join(f", {what} (patch {n})" for feature, n, what in OPTIONAL_PATCHES if feature in wk)
            + (", WebGPU on Dawn's Vulkan CPU adapter (build feature webgpu, 0067-0069)" if "webgpu" in wk else "")
            + "; CPU throttling as an OS quota (the row above); not applied (UNSUPPORTED in the plan and the report): "
            + (
                "WebGPU features and limits its software adapter lacks"
                if "webgpu" in wk
                else "WebGPU (WebKitGTK has no WebGPU backend)"
            )
            + "".join(f", {what} (no WebKit patch {n} here)" for f, n, what in OPTIONAL_PATCHES if f not in wk)
            + ("" if "touch" in host.webkit_features else ", touch (no WebKit patch 0007 here)")
            if host.webkit
            else f"no WebKit backend on this host: {host.webkit_reason or 'no LDS-patched WebKitGTK (native/webkit)'}",
            ON_DEVICE,
            acc=PLAUSIBLE,
        ),
    ]


def matrix(host: HostInfo) -> dict[str, Any]:
    return {"host": host.summary(), "platforms": list(PLATFORMS), "collect": COLLECT, "apply": apply_rows(host)}
