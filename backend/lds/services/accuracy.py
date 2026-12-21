"""Accuracy of a device surface LDS applies, stated next to its mechanism on
every validator, plan, report and capability row:

- bit_exact (bit-exact): what the page sees is the device's own value, for any input;
- class: as devices of this platform, architecture and GPU family show it, not necessarily this device's own;
- plausible: consistent and realistic, not the device's own value.

A row without a working mechanism (UNSUPPORTED, UNAVAILABLE, nothing applied) carries none, and so does a setting
that describes no device surface (network, storage, privacy protections, automation)."""

from __future__ import annotations

from typing import Literal

Accuracy = Literal["bit_exact", "class", "plausible"]
LEVELS: tuple[str, ...] = ("bit_exact", "class", "plausible")
WORDS = {"bit_exact": "bit-exact", "class": "class", "plausible": "plausible"}  # the UI's words

# Environment keys (BrowserEnvironmentConfig, also the WebKit runner's) that describe a device surface.
BY_KEY: dict[str, Accuracy] = {
    # a value the page reads back exactly as the device reported it
    **dict.fromkeys(
        (
            "timezone",
            "locale",
            "languages",
            "user_agent",
            "client_hints",
            "platform",
            "vendor",
            "hardware_concurrency",
            "device_memory",
            "screen",
            "viewport",
            "mobile",
            "device_scale_factor",
            "color_depth",
            "touch",
            "max_touch_points",
            "pointer",
            "hover",
            "color_scheme",
            "reduced_motion",
            "forced_colors",
            "geolocation",
            "webgpu",  # on or off: navigator.gpu's adapter is there or not
            "webgl_caps",  # the device's limits, precision, sample counts and extensions, by lowering the host's
            "webgpu_caps",  # the device's WebGPU features, limits and canvas format, by lowering the adapter's
            "webgl_max_contexts",  # a page's active WebGL context limit
            "audio_output",  # AudioContext.sampleRate and maxChannelCount
            "standalone",
            "audio_session",
            "webrtc",  # RTCPeerConnection there or not (its ICE: network.webrtc_ice, plausible)
            "pdf_viewer",
            "tls_trust_anchor_ids",  # the ClientHello's Trust Anchor IDs extension there or not, as the device's
            "do_not_track",  # DNT and navigator.doNotTrack (Chrome's pref)
            "reduce_accept_language",  # navigator.languages of the first language only (ReduceAcceptLanguage)
            "blocked_permissions",  # the permission states the device's browser answers (content settings)
        ),
        "bit_exact",
    ),
    "webgl": "class",  # the WebGL backend (host GPU or SwiftShader)
    "shader_precision": "class",  # mediump/lowp in binary16 or highp, as GPUs of the class compute them
    # SwiftShader's dithering, filtering weights and math with a GPU's traits, not the device's pixels
    "webgl_render": "plausible",
    "fonts": "class",
    # powerEfficient per codec as the device answered for 1080p30: other sizes or profiles its decoder lacks may differ
    "media_hw": "class",  # the device's family names, the files are this host's (other versions, open substitutes)
    "enable_widevine": "class",  # Chrome with protected content blocked, or a Widevine CDM (not the device's level)
    "tcp_fingerprint": "class",  # the presented OS's SYN (lds.network.tcpfp), not captured from the device
    "tls": "class",  # a model of the browser's TLS/HTTP2 fingerprint (curl-impersonate), not the device's handshake
    "noise": "plausible",  # the profile's static noise, not the device's output
    "noise_readback": "plausible",  # the same noise on getImageData (opt-in), not the device's output
    "portable_rendering": "plausible",  # the portable Skia baseline, not the device's raster
    # CPU raster as devices of this architecture compute it (arm64: Skia's NEON code, bit for bit; x86: one level,
    # its reciprocal estimates this CPU vendor's unless raster_vendor), and the device OS's sin/cos (bionic: Android's
    # own code)
    "raster_arch": "class",
    # a vendor's RCPPS/RSQRTPS (patch 0071): models equal to an Intel and an AMD CPU on every input
    "raster_vendor": "bit_exact",
    "libm": "class",
    # text parameters and metric rules of the OS (patch 0033): Android's own (FreeType and Skia as there); macOS's and
    # Windows' are plausible (consistency.param_accuracy, the Device Lab rows): CoreText and DirectWrite do not run
    "font_platform": "class",
    # Android's character fallback: Skia's order over the profile's fonts.xml (patch 0053; fontconfig's rules without
    # it, plausible); the style match and synthetic bold are fontconfig's and Blink's Linux rules
    "font_fallback": "class",
    # WebAudio's code paths of the device class (patch 0034): Android's with bionic's libm are its class's (Blink's
    # NEON code and RustFFT's NEON planner, bit for bit); macOS's and Windows' are plausible (consistency.audio_class):
    # a Mac's Biquad runs (patch 0056) but vDSP's sums, Apple's and Microsoft's libm do not; libm "cr" (CORE-MATH for
    # Apple's) is plausible too
    "audio_arch": "class",
    # the default NaN of an ARM CPU in float typed array and DataView stores (patch 0036): what every ARM device's
    # arithmetic gives; WebAssembly's own stores and a NaN a page negated or wrote by its bits stay this host's
    "default_nan": "class",
    "max_fps": "class",  # the device's frame rate (requestAnimationFrame cadence), measured, never exact
    # a WebKit session's device rows (lds.devicelab.engines.DEVICE_ROWS): the captured value; one derived from the
    # device's platform is class (the plan says so per row)
    **dict.fromkeys(
        ("window", "screen_avail", "color_gamut", "dynamic_range", "screen_orientation", "safe_area"), "bit_exact"
    ),
    "device_api": "class",
    # a WebKit session's WebGL from the snapshot (lds.devicelab.engines.webgl_plan): the captured precision; WebGL in
    # workers and the Metal translated source from the device's platform (Safari 17+, ANGLE's Metal backend)
    "webgl_precision": "bit_exact",
    "webgl_workers": "class",
    "webgl_msl": "class",
    "safari_api": "bit_exact",  # Safari's API set: there or not, as captured; derived from the platform: class
    "base_latency": "bit_exact",  # 128 frames at the device's rate (WebKit patch 0025)
    # Safari's platform surfaces of a WebKit session (patches 0033-0039): what each row derives from (the plan says so
    # per row; a captured value is bit_exact)
    "media_types": "bit_exact",  # the device's isTypeSupported answers
    "storage_quota": "bit_exact",  # the captured MiB
    "eme": "class",  # Safari's key systems
    "capture_devices": "class",  # Safari's camera and microphone kinds
    "permission_states": "class",  # Safari's undecided state, or the profile's
    "apple_css": "class",  # the keywords WebKit's Cocoa builds parse
    "accept_language": "plausible",  # Safari's form of the header for the languages
    "apple_css_colors": "plausible",  # Apple's published defaults, not captured
    "apple_css_fonts": "plausible",
    "render_theme": "plausible",
    "raster": "plausible",  # never CoreGraphics' pixels
    "intl": "class",  # Apple's ICU release, not the device's OS build
    "cpu_throttling_rate": "plausible",  # a measured slowdown towards the device's speed
    "gpu_throttling_rate": "plausible",  # the GPU process's measured slowdown towards the device's GPU benchmarks
    "battery": "plausible",
    "netinfo": "plausible",
    # the API set of Chrome on the presented platform (this build's runtime_enabled_features.json5), not the device's
    "api_platform": "class",
    "api_answers": "plausible",  # a person who dismisses the share sheet, picker or chooser; Bluetooth on, NFC asks
    # patches 0041-0043: the captured values exactly; a part the capture did not measure
    # (the area's or the window's position) is placed where the class has it
    **dict.fromkeys(
        ("screen_avail", "window", "mobile_window", "screen_label", "screen_internal", "keyboard_layout"), "bit_exact"
    ),
    **dict.fromkeys(("screen_single", "screens"), "bit_exact"),  # isExtended and the captured screen details
    **dict.fromkeys(("any_pointer", "any_hover"), "bit_exact"),
    "screen_avail_size": "plausible",  # the size the device's, availLeft/availTop 0,0
    "screen_avail_class": "plausible",  # Chrome on Android's whole screen, a Windows PC's above a 48/40 px taskbar
    "keyboard_layout_class": "class",  # Android's empty map; the language's Windows or XKB layout (its tables)
    "cpu_performance": "bit_exact",  # navigator.cpuPerformance as captured (Chrome's own pref)
    "cpu_performance_class": "class",  # the class Chrome gives the thread count of an unknown CPU model
    "window_size": "plausible",  # the size the device's, the position the available area's corner
    "window_frame": "plausible",  # a frameless capture's page in its OS's browser frame (emulation.WINDOW_FRAME)
    "browser_controls": "class",  # the toolbar at the page's top; scrolling does not hide it
    "viewport_pixels": "bit_exact",  # patch 0130: the captured visual viewport's pixels
    "virtual_keyboard": "plausible",  # Gboard's class height, the capture cannot open a keyboard
    "orientation_lock": "class",  # Android's rules: fullscreen only, the screen turns
    "touch_input": "class",  # the device's view offset and one tap's fingertip; touches from Chromium's emulator
    "touch_input_class": "plausible",
    "soft_keyboard": "plausible",  # Android keyboards' 229 and composition, one model of them
    # patches 0044-0048
    "sensors": "plausible",  # synthetic readings of a phone at rest (or a desktop's none), not the device's sensors
    "battery_status": "plausible",  # the device's (or a class's) level and charging, discharging as a model
    "connection": "class",  # the link type and top speed of the device's class (Chrome on Android on Wi-Fi)
    "camera_facing": "class",  # front or back by camera name; the image is the profile's camera source
    "camera_formats": "plausible",  # the modes the capture measured (its ladder), not every mode of the camera
    "camera_photo": "plausible",  # the capture's ImageCapture ranges and the settings it had then, not live ones
    "microphone_modes": "bit_exact",  # the device's channel range and echo modes, as its Chrome lists them
    "video_devices": "bit_exact",  # only the profile's own cameras (patch 0050), none without one
    "speech_voices": "bit_exact",  # the captured voices in their order (speak() is silent)
    # a Windows speech pack's voices, a captured Mac's, Google Chrome on Linux's network ones
    "speech_voices_class": "plausible",
    "speech_recognition": "plausible",  # nobody speaks: no-speech, as a device nobody talks to
    "webauthn": "bit_exact",  # the captured answers and capabilities
    "webauthn_class": "class",  # the platform's: a platform authenticator and Bluetooth LE, or none on Linux
    # patch 0049
    # the codecs the device lacks answer no everywhere a page asks and do not play (patch 0051; without it plausible)
    "codecs_deny": "bit_exact",
    "media_containers": "bit_exact",  # patch 0134: extra MimeUtil containers registered by the device's browser
    "media_caps": "plausible",  # the device's answers per codec, alike at every resolution; decoded in software
    "media_caps_class": "plausible",  # the class's hardware decoders (H.264, VP9)
    "display_color": "bit_exact",  # the captured gamut and HDR in every media query
    "display_color_class": "plausible",  # the class's display
    "system_colors": "bit_exact",  # the captured colors of each keyword and scheme
    "scrollbars": "bit_exact",  # overlay or classic, as captured (the scrollbar's look is Chromium's Fluent one)
    "scrollbars_class": "class",  # a Mac's overlay scrollbars (trackpad), Windows's and Linux's Fluent 15 px
    # one notch's pixels; a Mac's acceleration is a model (patch 0052, plausible), a touchpad's precise deltas none
    "wheel_delta": "class",
    "wheel_delta_class": "class",
    "editing": "bit_exact",  # Blink's own editing code of the platform
    "editing_class": "bit_exact",
    # the device's formats, detect() decoding them with zxing-cpp (patch 0061; without it detect() finds none and
    # consistency.param_accuracy says plausible)
    "barcode_formats": "class",
    "barcode_formats_class": "class",
    "xr_modes": "plausible",  # isSessionSupported() as the device; requestSession() finds no runtime here
    "xr_modes_class": "plausible",
    "physical_memory": "plausible",  # V8's heap formula of the platform for the device's memory
    "physical_memory_class": "plausible",  # from navigator.deviceMemory, at most 8 GiB
    "icu_data": "class",  # the very ICU data Chrome on Android ships, of this build's Chromium version
    "icu_data_class": "class",
    "window_chrome": "class",  # window.chrome as Chrome on Android: loadTimes and csi, no chrome.app
}
# A row's own surface, where it differs from its key's: the engine's own value of an observation LDS compares with
# the device's (report rows "NATIVE (engine's own value)"); equal on one probe proves only the class for raster
# and DSP output, while V8's Math (fdlibm on every platform) and a single value are the device's for any input.
OWN: dict[str, Accuracy] = {
    "render.canvas_geometry": "class",
    "render.canvas_text": "class",
    "render.canvas_encoders": "class",
    "render.canvas_cpu": "class",
    "cpu.libm_trig": "class",
    "render.text_metrics": "class",
    "render.text_scripts": "class",
    "audio.offline_render_hash": "class",
    "audio.compressor_sum": "class",
    "audio.offline_render_masked": "class",
    "capabilities.video_codecs": "class",
    "capabilities.audio_codecs": "class",
    # collector 1.11.0: layout, text and DSP output of fixed recipes
    "render.dom_rects": "class",
    "render.emoji_metrics": "class",
    "render.form_controls": "class",  # the engine version's UA stylesheet and theme over the font set
    "fonts.preferences": "class",
    "audio.buffer_integrity": "class",
}
# A row's own surface where LDS applies something to it through another key: the GPU 2D canvas drawn at the mobile
# GPU's binary16 precision (shader_precision fp16) is consistent with a phone's, not its own raster.
# MSAA coverage: SwiftShader's standard sample locations give a class's coverage levels per count, its
# resolve rounding is its own. A device's translated shaders: ANGLE's own translator for its backend with
# that backend's options, not its driver-version workarounds or the HLSL a D3D link adds.
APPLIED: dict[str, Accuracy] = {
    "render.canvas_geometry": "plausible",
    "gpu.webgl2.msaa_levels": "class",
    "gpu.webgl.translated_shader": "class",
    "gpu.webgl.dither": "plausible",  # ANGLE's Android dither emulation, not the device driver's own pattern
}
# GPU identity by mode: the captured strings, or a bucket (the class of the host's GPU); host: not the device's
IDENTITY: dict[str, Accuracy] = {"device": "bit_exact", "masked": "class"}
NO_MECHANISM = ("", "-", "UNSUPPORTED", "UNAVAILABLE")


def working(mechanism: str) -> bool:
    """The mechanism applies something (or the engine's own value holds): not UNSUPPORTED, UNAVAILABLE or NONE."""
    return mechanism not in NO_MECHANISM and not mechanism.startswith(("NONE", "UNSUPPORTED", "UNAVAILABLE"))


def of(
    key: str,
    mechanism: str,
    *,
    identity: str | None = None,
    noise: str | None = "profile",
    parameter: str = "",
) -> Accuracy | None:
    """The accuracy of a row applied by `mechanism` for environment `key`; None when nothing works or the key is no
    device surface. `identity`: the GPU identity mode (device: the captured strings; masked: a bucket, the class;
    host: the host's own strings, not the device's); `noise`: the noise mode (device: the host's own output);
    `parameter`: the row's parameter, for the engine's own value of an observation (OWN)."""
    if not working(mechanism):
        return None
    if mechanism.startswith("NATIVE (engine's own value)"):
        return OWN.get(parameter, "bit_exact")
    if parameter in APPLIED:
        return APPLIED[parameter]
    if key == "webgl_identity":
        return IDENTITY.get(identity or "")
    if key in ("noise", "noise_readback") and noise != "profile":
        return None
    return BY_KEY.get(key)
