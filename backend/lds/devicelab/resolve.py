"""Resolver: lab profile + snapshots -> session environment and the rows LDS expects to apply.

It only uses mechanisms that really change the browser (Chromium flags, the LDS build's --lds-* switches, process
env, the profile's PulseAudio and fontconfig, LDS patch 0005 restrictions; CPU throttling is patch 0070, no DevTools).
Everything else becomes an UNSUPPORTED or INFO row with the reason. GPU identity strings (patch 0006) are reported
values only, labelled EMULATED (LDS patch); noise (patch 0007) is keyed by the lab profile's own seed."""

from __future__ import annotations

import contextlib
import dataclasses
import re
import socket
import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from pydantic import JsonValue, ValidationError

from lds.devicelab import noise, open_fonts
from lds.devicelab.calibrate import control_medians
from lds.devicelab.fonts import ANDROID_EMOJI_3D, identity_platform
from lds.devicelab.schemas import (
    CATEGORIES,
    CPU_CLASS_OS,
    GPU_SET,
    SURFACES,
    Adapter,
    ConfigurationSettings,
    DeviceSnapshotDoc,
    ExpectedRow,
    Issue,
    LabProfileCreate,
    Plan,
)
from lds.devicelab.validator import Issues, os_name, well_typed
from lds.network import tcpfp
from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import (
    EXT_PARAM_LIMITS,
    REPORTED_LIMITS,
    SAMPLE_FORMATS,
    SIZE_LIMITS,
    SYSTEM_FONT_KEYWORDS,
    WEBGL_CLAMPABLE_LIMITS,
    WEBGL_LIMITS,
    WEBGL_PRECISION,
    WEBGPU_LIMITS,
    WEBKIT_CLAMPABLE_LIMITS,
    BatteryStatus,
    Brand,
    BrowserEnvironmentConfig,
    ClientHints,
    Connection,
    FontFace,
    FontSet,
    ScreenArea,
    ScreenDetail,
    SensorSet,
    SystemFont,
    TouchInput,
    WebGLCaps,
    WebGLIdentity,
    WebGLRender,
    WebGPUCaps,
    ext_param_limits,
)
from lds.services import accuracy, chrome_ranges, chrome_releases, exit_locale
from lds.services.accuracy import Accuracy
from lds.services.consistency import (
    BUILD_UNVERIFIED,
    IDENTITY_HINT,
    IDENTITY_UNSUPPORTED,
    NO_BUILD,
    NO_BUILD_HINT,
    NOISE_HINT,
    NOISE_UNSUPPORTED,
    PATCHED,
    READBACK_HINT,
    READBACK_SEEN,
    READBACK_UNSUPPORTED,
    UNAVAILABLE,
    UNSUPPORTED,
    UNVERIFIED_HINT,
    Context,
    _param_status,
    audio_class,
    low_bits_note,
)

EXIT_PLACE = (
    "the session's exit decides it at start (follow_exit): the language and locale of the exit's "
    "country, here the capture's until the session locates its exit"
)
NETWORK_ZONE = (
    "not applied: a timezone is location state, and a phone takes its zone from its network; the session takes the "
    "exit's zone from the network check at start (base profile's network, else this machine's exit check)"
)
NO_GPU_STRINGS = "physical GPU and driver strings are not substituted (ТЗ §22.1; GPU identity: host)"
IDENTITY_ALT = "GPU identity 'device' reports the captured strings (LDS patch 0006)"
REPORTED_ONLY = "reported strings only; rendering stays on the host GPU"
MASKED = "unavailable (masked)"  # what an UNMASKED_* row requests and observes in masked mode
NOISE_REASON = (
    "the lab profile's static seed: canvas/WebGL exports and offline audio are the same on every site and session "
    "and differ between profiles; getImageData stays exact unless the profile opts in (fingerprint.noise_readback)"
)  # the session's row adds what masking the low bits gives (consistency.low_bits_note, by the engine's features)
# the opt-in: getImageData too; privacy noise, not the device's output (plausible, as the noise row)
READBACK_REASON = (
    "getImageData gets the exports' static noise too (2D canvases), and with patch 0079 (noise_source_snapshot) so "
    "does a 2D canvas used as a WebGL texture, an ImageBitmap, a WebGPU copy or a VideoFrame; what a page renders "
    "into its own WebGL framebuffers stays exact: a page that reads the canvas sees what it would export, and "
    "putImageData of what it read is not noised again (an export decoded and drawn again reads the same: "
    "a page's canvas round trip). " + READBACK_SEEN
)
ON_DEVICE = "run the test on the captured device"
POWER = ("default", "low-power", "high-performance")  # requestAdapter()'s and getContext()'s powerPreference values
ANDROID_FILES = (
    "`lds fonts fetch android` (POST /device-lab/fonts/open) downloads AOSP's files into the font library; or upload "
    "the device's own (adb pull /system/fonts) to it (Device Lab → Font library)"
)
NOT_CAPTURED = "not captured on the device: capture it again with the current capture page"
NO_GPU_HERE = "no GPU renders WebGL in this host's launch context"
# a Chromium session's ICE as a page sees it; a WebKit session's row is lds.devicelab.webrtc's
WEBRTC_ICE = "network.webrtc_ice"
WEBRTC_ICE_REASON = (
    "the session's ICE candidates (the capture page's data-channel offer, no STUN server): patch 0003 gives WebRTC one "
    "placeholder network under Chrome's own policy, behind the base profile's proxy through the LDS relay "
    "(the proxy's UDP where it relays it, every datagram dropped where it does not), else on the network's default "
    "route (0092: a direct network, a VPN, a namespace), so a page gets one mDNS host candidate as from Chrome, never "
    "an address of this machine, its name announced on no LAN"
)
WEBRTC_ICE_LAN = "; with camera or microphone permission a page reads a home address made for the profile (patch 0176)"
WEBRTC_ICE_RESERVED = (
    "; with camera or microphone permission a page reads 192.0.2.1, an address of no network: this build has patch "
    "0176 without lan_ice"
)
WEBRTC_ICE_RELAY_ONLY = (
    "the session's ICE candidates (the capture page's data-channel offer, no STUN server): behind the base profile's "
    "proxy (the LDS relay), patch 0003 gives WebRTC one placeholder network under Chrome's own policy, "
    "so a page gets one mDNS host candidate as from Chrome, never an address of this machine, its name announced on "
    "no LAN; this build lacks 0092 (webrtc_mdns_direct): on a direct network or a VPN WebRTC keeps to the default "
    "route (no host candidate)"
)
WEBRTC_ICE_OLD = (
    "this Chromium build lacks patch 0003's webrtc_mdns_host: WebRTC keeps to the default route "
    "(default_public_interface_only), so a page gets no host candidate where Chrome gives one mDNS name"
)
MDNS_ICE = {"types": ["host"], "protocols": ["udp"], "host": ["mdns"], "raddr_hidden": True}
# Chrome on Android has no mDNS responder: a page gets the phone's own LAN address, camera or not (patch 0176)
ANDROID_ICE = {**MDNS_ICE, "host": ["ipv4"]}
WEBRTC_ICE_ANDROID = (
    "; on Android Chrome names its LAN address itself (no mDNS there), so patch 0176 gives the placeholder network a "
    "192.168.0.0/16 address of the profile's own"
)
NO_ICE = {"types": [], "protocols": [], "host": [], "raddr_hidden": True}
WEBRTC_ICE_DIRECT = (
    "the session's network gives WebRTC no placeholder network (a proxy on a build without the UDP relay: no WebRTC "
    "UDP at all; a direct network or a VPN on a build without patch 0092: the default route only) under Chrome's own "
    "policy, so "
    "a page gets no candidate, never an address of this machine"
)
WEBRTC_ICE_MECHANISM = "NATIVE (LDS patches 0003 and 0092: one placeholder network, Chrome's own policy)"
WEBRTC_ICE_MECHANISM_RELAY = "NATIVE (LDS patch 0003 behind the proxy's UDP relay; none without it on this build)"
WEBRTC_ICE_MECHANISM_NONE = "NATIVE (Chrome's own policy: no UDP candidate on this network)"
TRUST_ANCHOR_IDS = 0xCA34  # the ClientHello extension of Chrome's TLSTrustAnchorIDs feature
TLS_TAI = "browser.tls_trust_anchor_ids"  # its row: whether the session's ClientHello carries it (Resolver)
TLS_TAI_OFF = "Chromium's stock feature TLSTrustAnchorIDs off (--disable-features): 16 extensions where Chrome sends 17"
TLS_TAI_ON = "this build's stock ClientHello, as Chrome's, carries it"
# browser.tls_hello where LDS turns Trust Anchor IDs off: still the stack's own hello but for that one stock feature
TLS_HELLO_SWITCHED = (
    "LDS turns one stock feature of it off, Trust Anchor IDs (the browser.tls_trust_anchor_ids row); the session's "
    "own value is compared with the device's"
)


def direct_ice(row: ExpectedRow) -> ExpectedRow:
    """a Chromium session whose network gives WebRTC no placeholder network shows no ICE candidate
    (WEBRTC_ICE_DIRECT), so that is what its row asks, not an mDNS host candidate."""
    if row.parameter != WEBRTC_ICE or row.plan != "APPLY":
        return row
    differs = "" if row.source in (None, NO_ICE) else f"; the device's page saw {row.source}"
    update = {"requested": NO_ICE, "reason": WEBRTC_ICE_DIRECT + differs, "mechanism": WEBRTC_ICE_MECHANISM_NONE}
    return row.model_copy(update=update)


NOT_CAPTURED_WEBGPU = "not captured on the device: capture it again with a current capture page (collector 1.6.0)"
RENDER_PROBES = ("webgl.dither", "webgl.filtering", "webgl.math")  # collector 1.5.0
DITHER_FORMATS = ("RGB565", "RGBA4", "RGB5_A1")
FILTER_FINE = 11  # webgl.filtering's bits from 2048 samples per texel: 11 means 11 or more (SwiftShader's fp32)
MATH_GPU = -16.0  # log2 of the largest error a GPU's math shows (GPUs: about -21 to -23; stock SwiftShader -12.6)
# sin of large inputs below this: the device reduces them accurately, as Apple's GPUs (-23.2 on an M4; SwiftShader's
# fp32 reduction and a Mali about -13, -14): patch 0027's math_precise
MATH_PRECISE = -20.0
# What SwiftShader's functions show on the capture page's webgl.math (log2 of the largest error; LDS builds of
# 158.0.8127.88 on Linux and macOS, README of patch 0027): "fp32" the functions patch 0027 leaves, the others by its
# items; a function absent from the drawing's (stock tan, sin of large inputs) is not known. The report accepts a
# factor 8 (MATH_SLACK), so a device's coarser functions (Direct3D 11's and Adreno's asin and acos, 2^-14) stay apart.
SWIFTSHADER_MATH = {
    "fp32": {"asin": -24.3, "atan": -23.4, "exp": -21.5, "exp2": -22.5, "log": -23.6, "log2": -23.8, "pow": -20.7,
             "sqrt": -24.1, "inversesqrt": -25.0},
    "stock": {"sin": -12.6, "cos": -12.6, "acos": -14.4},
    "math": {"sin": -20.5, "cos": -21.7, "tan": -19.0, "acos": -22.7, "sin_large": -13.0},
    "math_precise": {"sin": -24.4, "tan": -22.9, "sin_large": -24.1},
    "tan_rcp12": {"tan": -12.1},
}  # fmt: skip
MATH_SLACK = 3.0
NO_WEBGL2_PROBE = "applied, not measured: the probe needs WebGL2, which the profile turns off"
PRECISION_KEY = "FRAGMENT_SHADER.MEDIUM_FLOAT"  # what tells a binary16 GPU class from a highp one
GPU_CANVAS = (
    "drawn on SwiftShader through Chromium's GPU 2D canvas at the mobile GPU's binary16 precision (patch 0024; Skia's "
    "half types are mediump): consistent with a phone's GPU canvas, not its own raster (its rasterization rules and "
    "Skia's code paths differ); compared with the device's hash"
)


def precision_class(bits: Any, prec: Any) -> str | None:
    """How a GPU computes mediump/lowp: "fp16" (mobile GPUs) or "highp" (desktop, Apple), from the capture's
    measurement (webgl.computed_precision), else from what getShaderPrecisionFormat reported (webgl.precision,
    the report of a GPU that is not SwiftShader matches its arithmetic); None without either."""
    if isinstance(bits, dict) and isinstance(bits.get(PRECISION_KEY), int):
        return "fp16" if bits[PRECISION_KEY] < 23 else "highp"
    f = prec.get(PRECISION_KEY) if isinstance(prec, dict) else None
    if isinstance(f, list) and len(f) == 3 and isinstance(f[2], int):
        return "fp16" if f[2] < 23 else "highp"
    return None


def computed_bits(cls: str) -> dict[str, int]:
    """The capture page's webgl.computed_precision of a GPU class: mantissa bits of lowp, mediump and highp."""
    low = 10 if cls == "fp16" else 23
    return {f"{s}.{k}": 23 if k == "HIGH_FLOAT" else low for s in ("VERTEX_SHADER", "FRAGMENT_SHADER")
            for k in ("LOW_FLOAT", "MEDIUM_FLOAT", "HIGH_FLOAT")}  # fmt: skip


NOT_CAPTURED_SC = "not captured on the device: capture it again with a current capture page (collector 1.2.0)"
NOT_CAPTURED_SC3 = "not captured on the device: capture it again with a current capture page (collector 1.3.0)"
# patches 0041-0043: what a plan says of a phone's surfaces the capture cannot measure
PHONE_WINDOW = "a phone's browser window is its whole screen (outerWidth/outerHeight, screenX/screenY 0)"
FRAMELESS = (
    "the capture's window is only its page (outerWidth/outerHeight = innerWidth/innerHeight outside fullscreen, as "
    "headless Chrome's: LD8): the page in its OS's browser frame at the available area's corner, within that area "
    "(emulation.desktop_window)"
)
CONTROLS_CLASS = (
    "not captured (collector 1.3.0): Chrome on Android's toolbar, {top} CSS px above the page at its top (lvh is svh "
    "plus it); scrolling does not hide it"
)
CONTROLS_CAPTURED = (
    "the device's toolbar ({top} CSS px: lvh - svh) above the page at its top; scrolling does not hide it"
)
KEYBOARD_INFO = (
    "an on-screen keyboard of {osk} CSS px (Chrome on Android with Gboard, a class value: the capture page cannot open "
    "one) covers the page's bottom while an editable the person tapped has the focus: visualViewport.height shrinks, "
    "innerHeight stays (patch 0041)"
)
LOCK_INFO = (
    "screen.orientation.lock() as on Android: SecurityError outside fullscreen; in fullscreen a lock turns the screen "
    "(width/height swap, orientation and angle change) until unlock or leaving fullscreen (patch 0041)"
)
SOFT_KEYS_INFO = (
    "typing into an editable gives Android keyboard events: keydown/keyup 'Unidentified' keyCode 229 around the text, "
    "words composed (compositionstart/update/end, insertCompositionText); other keys as a hardware keyboard's "
    "(patch 0043)"
)
TAP_REASON = (
    "a phone's touch from the session's press: pointerType touch, the fingertip's size and force, the view offset"
)
# Engines LDS can genuinely run as a browser profile per host OS: Chromium (Blink) on every host. A WebKit device is
# verified once on WebKitGTK where the host has it (HostInfo.webkit, lds.devicelab.engines), which is no browser
# profile. A device engine outside its host's set is string-level only in a browser profile.
HOST_ENGINES = {"linux": {"blink"}, "windows": {"blink"}, "macos": {"blink"}}
NO_PATCH = "this Chromium build lacks LDS patch 0005 (feature webgl_caps)"
NO_ANGLE = "this Chromium build lacks LDS patch 0020 (feature webgl_caps_angle): only the size limits are lowered"
ANGLE_ALT = "install an LDS Chromium build with patch 0020 (native/chromium)"
RAISE = "LDS lowers capabilities only; it never shows more than this renderer has"
# Limits SwiftShader's raised ones (patch 0023) still stay below on some devices, and why
RAISED_MOST = {
    "MAX_VIEWPORT_DIMS": "its edge setup's 32-bit fixed-point arithmetic holds primitives up to 16384 pixels across "
    "(Pixel 9a: 65536)",
}
# What SwiftShader draws of a limit it reports higher (patch 0023, swiftshader_viewport: viewports up to 65536)
DRAWN_MOST = {"MAX_VIEWPORT_DIMS": 16384}
# Video codecs this build decodes itself (media::IsDecoderBuiltInVideoCodec, proprietary_codecs): patch 0022 answers
# decodingInfo's powerEfficient for them as the device does
BUILTIN_CODECS = ("h264", "vp8", "vp9", "av1")
CHROME_ANDROID_CONTEXTS = 8  # content/renderer/webgraphicscontext3d_provider_impl.cc: active WebGL contexts on Android
PATCH_ALT = "install an LDS Chromium build with patch 0005 (native/chromium)"
NO_WEBKIT_PATCH = "the WebKitGTK this host loads lacks LDS WebKit patch 0018 (feature webgl_caps)"
WEBKIT_PATCH_ALT = "build the LDS WebKitGTK prefix with patch 0018 (native/webkit/build.sh)"
BUILD_ALT = "install the LDS-patched Chromium build (native/chromium)"
# The optional LDS WebKit patches (lds.runtime.webkit.FEATURE_MARKERS, PATCH_FEATURES): feature, patch, what it
# applies: the device's WebGL and audio rate, Safari's platform surfaces.
OPTIONAL_PATCHES = (
    ("webgl_workers", "0017", "WebGL in workers"),
    ("webgl_caps", "0018", "the device's WebGL extensions, limits and precision"),
    ("webgl_msl", "0019", "WEBGL_debug_shaders in Metal"),
    ("audio_sample_rate", "0025", "the device's audio sample rate"),
    ("media_types", "0033", "the device's media types"),
    ("eme_fairplay", "0034", "Safari's FairPlay key system"),
    ("storage_languages", "0035", "the storage quota and Accept-Language"),
    ("apple_css", "0036", "Safari's -apple-* CSS, system colors and system fonts"),
    ("render_theme", "0037", "Safari's form controls"),
    ("form_control_metrics", "0045", "Safari's form control metrics"),
    ("portable_raster", "0038", "canvas and text without this host's traits"),
    ("capture_devices", "0039", "the device's cameras and microphone"),
    ("speech_voices", "0041", "the device's speech voices"),
    ("webauthn", "0042", "Safari's WebAuthn answers"),
    ("noise_readback", "0048", "profile noise on getImageData"),
)
# V8's default stack (KB) and the capture probe's first-run depth with it on LDS Chromium 158 (x86-64; 12885-14554
# measured, its first run varies by the moment V8 tiers up): the device's depth scales the stack (Resolver._js_stack)
WEBRTC_ICE_NONE = (
    "the device's page got no ICE candidate without a STUN server: its WebRTC IP handling policy sends no UDP but "
    "through a proxy (disable_non_proxied_udp, Vanadium's default: its patch 0108), Chrome's own pref here too"
)
PDF_REASON = (
    "navigator.pdfViewerEnabled and its five PDF plugins as the device's browser has them (Chrome's pref "
    "plugins.always_open_pdf_externally)"
)
DNT_REASON = "Do Not Track (DNT header, navigator.doNotTrack) as the device's browser sends it (Chrome's pref)"
REDUCED_LANGUAGES = (
    "the device's navigator.languages is only its first language while its Accept-Language has more: Chromium's "
    "ReduceAcceptLanguage, on by default in Vanadium (its patch 0134), so the session's page sees the first only"
)
PERMISSIONS_REASON = (
    "the permissions Chromium has a content setting for, as the device's page saw them: the ones it denies are blocked "
    "for every site (Default/Preferences), as Vanadium's defaults (sensors, background sync) or the user's choice; "
    "camera and microphone are granted by the session's verify as the device's page was; the rest are Chromium's"
)
STORAGE_ACCESS_FIRST_PARTY = (
    "Chromium answers permissions.query({name: 'storage-access'}) granted on a first-party page, whatever the "
    "content setting; a capture that saw prompt there is another browser's answer, which this build does not expose"
)
V8_STACK_KB = emulation.V8_STACK_KB
V8_DEPTH = 13890  # calibrated: Mac Chrome's depth then gives a page's plain recursion counter 3977, a Mac's own
JS_STACK_REASON = (
    "V8's stack scaled to the device's recursion depth (--js-flags=--stack-size, KB): ARM64 frames are "
    "bigger; the first run varies by about 10% with V8's tiering"
)
JS_STACK_ARM = (
    "V8's own stack, as the device's (an ARM device on this ARM host: the same frames), with what LDS's "
    "switches take of the renderer's stack added"
)
JS_STACK_ARM64_FRAMES = (
    "V8's own stack with ARM64's frame sizes on this x86-64 host (patch 0115, --js-flags=--lds-arm64-frames: every JS "
    "frame padded as ARM64's 16-byte stack alignment pads it), so cold and warmed-up recursions go as deep as on the "
    "device; less what a Mac's renderer holds of it before a page's task beyond this host's (Chrome 158 measured on "
    "each); the first run still varies with V8's tiering"
)
OWN = "NATIVE (engine's own value)"  # LDS changes nothing: the engine's own value equals the device's
# Engine output on the capture's fixed recipes: parameter -> (adapter, why this host's value may differ
# from the device's). LDS applies nothing to them yet; the session's own value is compared with the device's: APPLIED
# with mechanism OWN when equal, else UNSUPPORTED with that reason (lds.devicelab.report.compared_row).
COMPARED: dict[str, tuple[Adapter, str]] = {
    "render.canvas_geometry": (
        "browser",
        "this host's 2D raster (Skia's x86 code paths, its GPU or SwiftShader) is not the device's; a session on "
        "this host's GPU draws the 2D canvas there, as Chrome does; on SwiftShader, unless the raster is left to this "
        "host, it is drawn on the CPU, in the device class's code paths or, a CPU without them, this host's",
    ),
    "render.canvas_text": (
        "fonts",
        "text rasterisation (the fonts, hinting and antialiasing of this host) is not the device's",
    ),
    "fonts.coverage": (
        "fonts",
        "the scripts and emoji this host's fonts draw are not the device's",
    ),
    "render.canvas_encoders": (
        "browser",
        "the image encoders compress what the canvas drew: its raster is this host's; "
        "libwebp and libjpeg-turbo themselves give the same bytes from the same pixels on x86-64 and AArch64",
    ),
    "render.canvas_cpu": (
        "browser",
        "this host's CPU raster code paths (its x86 level from CPUID) are not the device class's",
    ),
    "cpu.libm_trig": (
        "browser",
        "the C library's sin and cos (DOMMatrix, canvas rotate, CSS transforms) are this host's glibc, not the "
        "device OS's (bionic: --lds-libm; Apple's and Microsoft's are not reproduced)",
    ),
    "render.text_metrics": (
        "fonts",
        "the generic families resolve to other fonts or metrics here than on the device",
    ),
    "render.text_scripts": (  # collector 1.13.3: text_metrics' runs apart, which script's fallback differs
        "fonts",
        "the generic families or their fallback for a script resolve to other fonts or metrics here than on the device",
    ),
    "cpu.math": (
        "browser",
        "the engine's math library differs: V8 has the same fdlibm port on every platform, so another Chrome version "
        "or engine; WebKitGTK calls this host's glibc libm, Safari Apple's",
    ),
    "cpu.nan_sign": (
        "browser",
        "this host's CPU has another default NaN: x86 sets the sign bit, ARM does not; Chromium stores ARM's with "
        "--lds-arm-default-nan (patch 0036), WebKitGTK's JavaScriptCore keeps this host's",
    ),
    "audio.offline_render_hash": (
        "audio",
        "WebAudio's signal processing runs on this host's code paths and libm (--lds-audio-arch, --lds-libm)",
    ),
    "audio.compressor_sum": (
        "audio",
        "WebAudio's signal processing runs on this host's code paths and libm (--lds-audio-arch, --lds-libm)",
    ),
    "audio.offline_render_masked": (
        "audio",
        "WebAudio's signal processing runs on this host's code paths and libm (--lds-audio-arch, --lds-libm)",
    ),
    "browser.storage_quota_mb": (
        "browser",
        "Chromium reports a static quota (10 GiB plus the origin's usage, as Chrome on every platform); another "
        "browser reports its own share of the disk",
    ),
    # collector 1.11.0: what public fingerprinting tools read
    "platform.ua_data": (
        "browser",
        "the brands and GREASE are this build's major's with the hints LDS sets, the full version the device's when it "
        "ran this major (patch 0060, ch_full_version), else the most served one; another browser or major lists others",
    ),
    "cpu.js_engine": (
        "browser",
        "error messages are this session's engine's (V8 of this build, JavaScriptCore of WebKitGTK), not the device "
        "browser's version",
    ),
    "gpu.webgl.context_attributes": (
        "webgl",
        "the default WebGL context's attributes are this host's GPU stack's, not the device's",
    ),
    "gpu.webgl.extension_parameters": (
        "webgl",
        "LDS lowers point size, line width, anisotropy, LOD bias, subpixel bits, views and clip/cull distances to "
        "the device's (patch 0020, webgl_caps_ext_params) and reports its combined draw buffers and pixel local "
        "storage planes (webgl_caps_pls_reported; ANGLE keeps binding its own); a value above this host's GPU "
        "stack's (ANGLE on its GL, SwiftShader), a fractional one and the rest (sync timeouts, the planes alone) stay "
        "its own",
    ),
    "gpu.webgpu.wgsl_features": (
        "webgl",
        "the WGSL language features are this build's Dawn's (none without WebGPU), not the device browser's",
    ),
    "display.media_features": (
        "display",
        "media features LDS does not set (display mode, contrast, forced colors, ...) answer as this session's window",
    ),
    "audio.buffer_integrity": (
        "audio",
        "WebAudio's compressor and analyser run on this host's code paths and libm (--lds-audio-arch, --lds-libm)",
    ),
    "fonts.preferences": (
        "fonts",
        "the default, system-ui and generic families resolve to other fonts or metrics here than on the device",
    ),
    "browser.navigator_extras": (
        "browser",
        "plugins, Do Not Track, Global Privacy Control and the legacy navigator are this session's browser's own",
    ),
    "browser.headless_inputs": (
        "browser",
        "permissions, window.chrome, the workers' renderer and the window's geometry are this session's, not the "
        "device browser's",
    ),
    "browser.worker_scopes": (
        "browser",
        "the workers' navigator, Intl and WebGL answers are this session's (its renderer is this host's GPU stack)",
    ),
    "browser.iframe_parity": (
        "browser",
        "an iframe's screen, navigator and media answers are this session's, as LDS sets them for the window",
    ),
    "browser.timezone_engine": (
        "browser",
        "zone rules and names are this engine's ICU and tzdata for the profile's zone, not the device OS's",
    ),
    "browser.tls_hello": (
        "browser",
        "the ClientHello is the session's stack's (a Chromium session's is Chrome's of the same major, WebKit's is "
        "curl_cffi's model of Safari), compared by JA4",
    ),
    "browser.http2": (
        "browser",
        "the HTTP/2 SETTINGS, window update, priority and pseudo-header order are the session's stack's, compared by "
        "the Akamai fingerprint",
    ),
    "browser.http_headers": (
        "browser",
        "the request headers are the session's browser's (a WebKit session's as the LDS TLS proxy shapes them: "
        "Safari's order where a Safari capture has the request's set of names), compared by name and order; read "
        "when Settings → Diagnostics names a network echo that answers this host's loopback page (tls_echo_url)",
    ),
    "browser.tcp_syn": (
        "browser",
        "the SYN is this host's kernel's, shaped as the profile's OS only where LDS applies a TCP signature",
    ),
    "browser.quic_hello": (
        "browser",
        "the QUIC Initial is the session's stack's (Chromium's of this build), compared by JA4",
    ),
    "render.form_controls": ("browser", "default control boxes and computed styles"),
    "capabilities.global_keys": (
        "browser",
        "the window's, navigator's, element's, document's and computed-style keys are this session's engine version's "
        "(WebTransport connections time out on GTK, and the Windows port lacks the API)",
    ),
    "capabilities.webrtc_codecs": (
        "browser",
        "the WebRTC video codecs are this build's, lowered to the device's (patch 0087, --lds-webrtc-codecs): a codec "
        "the device lacks is not offered. Patch 0150 decodes HEVC in software. Sending HEVC needs a real encoder",
    ),
    "capabilities.intl_output": (
        "browser",
        "Intl's output is this engine's ICU data for the profile's locale and zone, not the device browser's",
    ),
    "capabilities.storage_flags": (
        "browser",
        "storage is this session's profile's; the device browser's settings (private mode, blocked storage) are not "
        "reproduced",
    ),
    "render.dom_rects": (
        "browser",
        "layout of transformed boxes and text is this engine's with the profile's font set (the device's families "
        "where the font library has them) under this text stack's metrics, not the device's (CoreText's, "
        "DirectWrite's)",
    ),
    "render.emoji_metrics": (
        "fonts",
        "the emoji font is the profile's set's (the device's own file where the font library has it), measured by "
        "this text stack, not the device's (a Chrome Mac identity gets CoreText's Apple Color Emoji advance and box: "
        "patch 0033)",
    ),
}


def _without(key: str) -> Callable[[Any], Any]:
    return lambda v: {k: x for k, x in v.items() if k != key} if isinstance(v, dict) else v


def _without_ms(v: Any) -> Any:
    """worker_scopes without each scope's timing."""
    return {k: _without("ms")(s) for k, s in v.items()} if isinstance(v, dict) else v


def _any_chrome_version(v: Any) -> Any:
    """navigator_extras with appVersion's Chrome version as placeholder_ua puts it: the running build's is reported
    (a Chrome 157 capture's extras differ from a 158 session's by that alone)."""
    if isinstance(v, dict) and isinstance(v.get("app_version"), str):
        return {**v, "app_version": placeholder_ua(v["app_version"])}
    return v


def _iframe_any_chrome_version(v: Any) -> Any:
    """iframe_parity with its user agent's Chrome version as placeholder_ua puts it (a Chrome 157
    capture's iframe differs from a 158 session's by that alone, as navigator_extras does)."""
    frame = v.get("iframe") if isinstance(v, dict) else None
    if isinstance(frame, dict) and isinstance(frame.get("user_agent"), str):
        return {**v, "iframe": {**frame, "user_agent": placeholder_ua(frame["user_agent"])}}
    return v


def _field(key: str) -> Callable[[Any], Any]:
    return lambda v: v.get(key) if isinstance(v, dict) else v


def _engine_keys(v: Any) -> Any:
    """global_keys without the custom properties (--*) in computed_style: the capturing page's own stylesheet, which
    differs between the public capture page and the session's (collectors before 1.17.1 listed them)."""
    style = v.get("computed_style") if isinstance(v, dict) else None
    if not isinstance(style, list):
        return v
    kept = [k for k in style if not (isinstance(k, str) and k.startswith("--"))]
    counts = v.get("counts")
    counts = {**counts, "computed_style": len(kept)} if isinstance(counts, dict) else counts
    return {**v, "computed_style": kept, "counts": counts}


def _header_names(v: Any) -> Any:
    """http_headers by name and order: values hold the page's origin and per-request fields."""
    if not isinstance(v, dict):
        return v
    names = [h[0] for h in v.get("headers") or [] if isinstance(h, list) and h]
    return {"http_version": v.get("http_version"), "names": names}


# What of a compared value both sides must share: a part that changes per run or connection is left out (a worker's
# timing; V8's stack depth, which follows when its tiers compile the recursion; Chrome permutes TLS extensions per
# connection, which JA4 sorts)
COMPARED_VIEW: dict[str, Callable[[Any], Any]] = {
    "cpu.js_engine": _without("recursion_depth"),
    "browser.worker_scopes": _without_ms,
    "browser.tls_hello": _field("ja4"),
    "browser.quic_hello": _field("ja4"),
    "browser.http2": _field("akamai_fingerprint"),
    "browser.http_headers": _header_names,
    "browser.navigator_extras": _any_chrome_version,
    "browser.iframe_parity": _iframe_any_chrome_version,
    "capabilities.global_keys": _engine_keys,
    # the known-answer probes (BROWSER_NOISE): whether readouts are noised, not how many values a random salt changed
    "render.canvas_noise": _without("changed"),
    "audio.noise": _without("max_deviation"),
}
FORM_VERSION = "default controls were captured on Chrome "
COMPARED_REASON = "LDS applies nothing to it: the session's own value is compared with the device's"
# render.canvas_text of an Android identity (its text compared strictly, no FONT_PLAUSIBLE) whose device drew its 2D
# canvas on its GPU: the capture's canvas_geometry is not its own CPU canvas's (canvas_cpu, willReadFrequently), which
# LDS draws bit for bit (a Pixel 9a's: every host the same hash)
GPU_CANVAS_TEXT = (
    "the device drew this canvas on its GPU (its canvas_geometry is not its CPU canvas's, render.canvas_cpu, which LDS "
    "draws as the device's CPU does): Skia's GPU text (glyph atlas, distance-field text for the rotated line) is that "
    "GPU's, not reproduced; the text's fonts, fallback and widths are compared by "
    "render.text_metrics and render.text_scripts"
)
# Safari's advanced fingerprinting protection (WebKit 0087, LDS_FINGERPRINTING_PROTECTIONS), when the capture shows it
SAFARI_PROTECTION = (
    "WebKit's own advanced fingerprinting protection runs (LDS_FINGERPRINTING_PROTECTIONS of the LDS WebKit, "
    "native/webkit 0087: AdvancedPrivacyProtections::FingerprintingProtections, as Safari 26+ sets it for all "
    "browsing): its canvas and audio noise with a random salt per page and site, the screen as the viewport (a Mac) or "
    "iOS's fixed size (an iPhone, 0103); whether readouts are noised is compared, not the noised values"
)
SAFARI_PROTECTION_NOISE = (
    "the device's Safari noises canvas, WebGL and audio readouts itself (advanced fingerprinting protection, which "
    "the session runs: WebKit 0087), so the profile's static noise is not added on top"
)
# Android Chrome 157 and later, and this Chromium with --lds-libm=bionic / --lds-audio-arch=arm64: the capture
# page's DOMMatrix hash and offline-audio class. Earlier Chromium generations hashed other values.
ANDROID_LIBM_TRIG = "0034022d2e80cc68180b5d4b2fc48b262bbc3af6f29bccf0ad2f67516c1b2247"
ANDROID_AUDIO_HASH = "d784a99ef161fcadb4f60739c1e8ac187c899b078fc097ac3904efbe7e0bddfe"
ANDROID_AUDIO_COMPRESSOR = 124.08075415677013
ANDROID_AUDIO_MASKED = "8619e0cc4817531cf67ba603e4a5feedab22356d39509558174b8f2f1109612c"
ANDROID_CLASS_OUTPUT = {
    "cpu.libm_trig": ANDROID_LIBM_TRIG,
    "audio.offline_render_hash": ANDROID_AUDIO_HASH,
    "audio.compressor_sum": ANDROID_AUDIO_COMPRESSOR,
    "audio.offline_render_masked": ANDROID_AUDIO_MASKED,
}
ANDROID_CLASS_REASON = (
    "this Chromium with the Android class (--lds-libm=bionic, --lds-audio-arch=arm64) produces the Chrome 157 and "
    "later Android value; the capture's is an earlier Chromium generation's"
)
# AOSP Android 16/17 canvas probe at 16 px (Roboto, Noto Serif, Droid Sans Mono, Dancing Script, Noto CJK, emoji).
# Script runs are Latin, digits, Cyrillic, Han; the emoji run is left out (its advance is the emoji font's).
AOSP_TEXT_WIDTH = {
    "serif": 252.26565551757812,
    "sans-serif": 237.89846801757812,
    "monospace": 275.9609680175781,
    "system-ui": 237.89846801757812,
    "cursive": 208.0821990966797,
    "fantasy": 252.26565551757812,
}
AOSP_TEXT_SCRIPTS = {
    "serif": (134.1953125, 35.78125, 29.7421875, 16.000030517578125),
    "sans-serif": (123.3515625, 35.96875, 26.78125, 16.000030517578125),
    "monospace": (144.0234375, 38.40625, 19.203125, 16.000030517578125),
    "system-ui": (123.3515625, 35.96875, 26.78125, 16.000030517578125),
    "cursive": (95.96817016601562, 33.02406311035156, 26.528045654296875, 16.000030517578125),
    "fantasy": (134.1953125, 35.78125, 29.7421875, 16.000030517578125),
}
MISSING_ANDROID_EMOJI_3D = (
    "the capture measures Noto 3D Emoji (40 px advance and a uniform 38 px ink box at 32 px). "
    "The font library lacks the pinned Noto-3D-192.ttf. AOSP's COLRv1 fallback measures U+1F603 "
    "at 19.921875 px instead of 20 px in the 16 px text probe"
)
OEM_ANDROID_TEXT = (
    "the capture's generic-family widths are not AOSP Android's (the fonts.xml files this library draws: Roboto, "
    "Noto Serif, Droid Sans Mono, Dancing Script and their fallbacks); the device's own font files are not in the "
    "library"
)
CAMERA_OLD_CHROME = (
    "Chrome {major}'s getUserMedia selection over these camera modes is not this Chromium build's (Chrome 157 and "
    "later captures of the same selection match)"
)
APPLIED_REASON = {
    "raster_arch": "the device class's CPU raster code paths (--lds-raster-arch, patch 0031); the session's value is "
    "compared with the device's",
    "libm": "the device OS's sin and cos (--lds-libm, patch 0032); the session's value is compared with the device's",
    "font_platform": "the device OS's text parameters and metric rules (--lds-font-platform, patch 0033) over the "
    "profile's font set; the session's value is compared with the device's",
    "fonts": "the profile's font set; the session's value is compared with the device's",
    "audio_arch": "the device class's WebAudio code paths (--lds-audio-arch, patch 0034) with the device OS's libm "
    "where LDS has it (--lds-libm); the session's value is compared with the device's",
    "default_nan": "the device's default NaN, ARM's, in float typed array and DataView stores (--lds-arm-default-nan, "
    "patch 0036); the session's value is compared with the device's",
}
# Why a Chromium identity's WebAudio rows stay plausible (consistency.audio_class), by the OS it presents.
AUDIO_PLAUSIBLE = {
    "macos": "plausible: Apple Silicon's NEON paths with the Mac's Biquad (--lds-audio-arch=arm64-apple, patch 0056), "
    "CORE-MATH standing in for Apple's libm (--lds-libm=cr); vDSP's convolver sums (vDSP_conv, vDSP_zvmul, "
    "vDSP_svesq) and Apple's own last bits are not published, so a Mac's hash is not expected",
    # a build with patch 0116 (audio_vdsp_apple): vDSP's sums as Accelerate computes them
    "macos-vdsp": "plausible: Apple Silicon's NEON paths with the Mac's Biquad and vDSP's convolver sums "
    "(--lds-audio-arch=arm64-apple, patches 0056 and 0116), CORE-MATH standing in for Apple's libm "
    "(--lds-libm=cr); Apple's exp10f and log10f, which DynamicsCompressor's decibels call, are not correctly rounded "
    "for 2,043,672 and 511 of the 2^32 floats, so a graph with a compressor may still miss a Mac's hash",
    # and patch 0118 (libm_apple): macOS's float exp10, log10, exp2 and log2
    "macos-apple": "plausible: Apple Silicon's NEON paths with the Mac's Biquad and vDSP's convolver sums "
    "(--lds-audio-arch=arm64-apple, patches 0056 and 0116), macOS's exp10f, log10f, exp2f and log2f "
    "(--lds-libm=cr, patch 0118); the rest of Apple's libm is not reproduced (CORE-MATH's powf, glibc's double sin "
    "and exp), "
    "so a Mac's hash is expected for the capture page's graph, not for every graph",
    "windows": "plausible: Chrome on Windows runs these x86-64 code paths, but its libm is Microsoft's UCRT (closed): "
    "its log2f and exp2f share glibc's code, its log10f and powf are its own",
    # an Intel Mac's capture (UA-CH architecture x86): the x86-64 class, which an x86 host runs natively; no Intel Mac
    # capture has checked it yet (the class path for one, should someone capture an Intel Mac)
    "macos-x86": "plausible: an Intel Mac's x86-64 code paths (--lds-audio-arch=x64-avx), CORE-MATH standing in for "
    "Apple's libm; Chrome on an Intel Mac takes vDSP's Biquad and convolver sums, which LDS models for Apple "
    "Silicon only (arm64-apple), so no Intel Mac's hash is expected",
}


def audio_plausible(env: BrowserEnvironmentConfig, features: frozenset[str] | set[str] = frozenset()) -> str:
    """Why the identity's WebAudio rows are plausible (AUDIO_PLAUSIBLE): a Mac's by its class (Apple Silicon or
    Intel) and, for Apple Silicon, whether the build models vDSP's sums (patch 0116); any other by its OS; "" for an OS
    without a reason."""
    from lds.runtime.browser import emulation

    os_name = chrome_ranges.target_os(env) or ""
    intel = os_name == "macos" and emulation.audio_arch(env) != "arm64-apple"
    vdsp = os_name == "macos" and not intel and "audio_vdsp_apple" in features
    apple = vdsp and "libm_apple" in features
    return AUDIO_PLAUSIBLE.get(
        f"{os_name}-x86" if intel else "macos-apple" if apple else "macos-vdsp" if vdsp else os_name, ""
    )


# Why a Chromium identity's text rows stay plausible (patch 0033 over LDS's portable text stack), by its text platform.
FONT_PLAUSIBLE = {
    "mac": "plausible: CoreText does not run here (Chrome on macOS' advances, glyph boxes, Apple Color Emoji box and "
    "synthetic bold over FreeType's outlines): its rasteriser draws a Mac's text pixels (render.canvas_text); {han}, "
    "{scripts}, and {pingfang}; a 1000-unit font's outline boxes are within 1/256 px (Skia's 64 px outlines in 26.6)",
    "win": "plausible: DirectWrite does not run here (Chrome on Windows' text parameters and metric rules over "
    "FreeType's outlines): its rasteriser and ClearType draw a Windows device's text pixels (render.canvas_text), its "
    "glyph boxes, advances and fallback are FreeType's and fontconfig's",
}
# How a Mac identity's Han falls back (FONT_PLAUSIBLE's {han}), by whether the build has patch 0099 (han_cascade)
HAN_FALLBACK = {
    True: "Han falls back as CoreText takes it (patch 0099): with a Han locale (the content's, the languages', the UI "
    "locale's) that language's face (PingFang SC, PingFang TC, Hiragino Kaku Gothic ProN, Apple SD Gothic Neo), "
    "else Songti SC after a serif or script font, PingFang SC after any other font{stand_in}, and after the system "
    "font {system_han}",
    False: "Han falls to the set's font for the script where CoreText's cascade takes Songti SC after a serif or "
    "script font and PingFang SC otherwise (.PingFang UI Text SC after the system font)",
}
# PingFang in a Mac identity's text (FONT_PLAUSIBLE's {pingfang}): drawn where the set has it (a macOS host's own
# face, CoreText's typeface: patch mac-0100, coretext_hvgl; elsewhere the user's imported PingFangUI.ttc through
# native/hvgl: patch 0128, hvgl_outlines), else not drawn by any stack here
PINGFANG = {
    True: "PingFang (hvgl outlines since macOS 26) is drawn: by CoreText on a macOS host (patch mac-0100), elsewhere "
    "from the user's imported PingFangUI.ttc by LDS's hvgl reader fitted to CoreText (patch 0128): its 永 "
    "16.32 px at 16 px with its trak, as on the device{pingfang_ui}",
    False: "PingFang (hvgl outlines since macOS 26, which FreeType cannot read) is not drawn here: at 16 px its 永 is "
    "16.32 px with its trak, .PingFang UI Text SC's 15.875, the set's 16 (sans-serif, monospace and fantasy 0.32 px "
    "narrower, system-ui 0.125 px wider); only a macOS host draws it (CoreText, patch mac-0100)",
}
PINGFANG_STAND_IN = ", for which Songti SC stands in (PingFang SC's line box, hhea 1060/-340/0)"
# Han after the system font (HAN_FALLBACK's {system_han}), by whether the set's PingFang is drawn by a build with
# patch 0129 (coretext_pingfang_ui): .PingFang UI SC's own faces, else the stand-in
SYSTEM_HAN = {
    True: ".PingFang UI SC's Text or Display face and instance as Chrome on macOS takes them (patch 0129: 154 of 154 "
    "at 11 weights and 14 sizes), from the user's imported PingFangUI.ttc",
    False: "Heiti SC standing in for .PingFang UI Text SC",
}
# Any other script's fallback (FONT_PLAUSIBLE's {scripts}), by whether the build has patch 0111 (coretext_cascade)
SCRIPT_FALLBACK = {
    True: "other scripts fall back through CoreText's cascade list of the primary font's class (patch 0111: serif, "
    "script, ornamental, monospace or sans, as macOS 27.2 lists them), the first face the set has with the character",
    False: "other scripts fall to fontconfig's font for the script where CoreText takes the primary font's cascade "
    "(after a sans face Lucida Grande for Hebrew, Geeza Pro for Arabic, Hiragino Sans for kana)",
}


def pingfang_drawn(fonts: FontSet | None, features: frozenset[str] | set[str]) -> bool:
    """The profile's set has PingFang SC itself, not an alias (a macOS host's own face, or the user's imported
    PingFangUI.ttc elsewhere), and the build draws its hvgl outlines: CoreText (mac-0100) or native/hvgl (0128)."""
    return (
        fonts is not None
        and "PingFang SC" in fonts.families
        and "PingFang SC" not in fonts.aliases
        and ("coretext_hvgl" in features or "hvgl_outlines" in features)
    )


def font_plausible(platform: str, features: frozenset[str] | set[str], pingfang: bool = False) -> str:
    """FONT_PLAUSIBLE[platform] with this build's Han fallback and whether the set's PingFang is drawn."""
    han = HAN_FALLBACK["han_cascade" in features].replace("{stand_in}", "" if pingfang else PINGFANG_STAND_IN)
    han = han.replace("{system_han}", SYSTEM_HAN[pingfang and "coretext_pingfang_ui" in features])
    scripts = SCRIPT_FALLBACK["coretext_cascade" in features]
    ui = (
        "; .PingFang UI SC, a face no page can name, too (patch 0129)"
        if "coretext_pingfang_ui" in features
        else "; .PingFang UI Text SC, a face no page can name, is not in the set (system-ui's 永 16 px where it is "
        "15.875: system-ui 0.125 px wider)"
    )
    return (
        FONT_PLAUSIBLE[platform]
        .replace("{han}", han)
        .replace("{scripts}", scripts)
        .replace("{pingfang}", PINGFANG[pingfang].replace("{pingfang_ui}", ui))
    )


# The capture's capabilities.apis keys whose presence one Blink runtime feature of emulation.API_FEATURES decides
# (collector 1.2.0; bluetooth, hid and local_font_access since 1.0.0): a session has the presented
# platform's set (emulation.platform_flags), compared key by key with the device's.
PLATFORM_APIS = {
    "bluetooth": "WebBluetooth", "hid": "WebHID", "local_font_access": "FontAccess", "web_share": "WebShare",
    "contacts": "ContactsManager", "web_nfc": "WebNFC", "digital_goods": "DigitalGoods",
    "barcode_detector": "BarcodeDetector", "eye_dropper": "EyeDropperAPI",
    "document_pip": "DocumentPictureInPictureAPI", "compute_pressure": "ComputePressure",
    "get_display_media": "GetDisplayMedia", "capture_controller": "CaptureController",
    "capture_handle": "CaptureHandle", "region_capture": "RegionCapture", "element_capture": "ElementCapture",
    "content_index": "ContentIndex", "file_system_observer": "FileSystemObserver", "language_model": "AIPromptAPI",
    "summarizer": "AISummarizationAPI", "translator": "TranslationAPI", "sink_id": "AudioOutputDevices",
    "media_capture": "MediaCapture", "register_protocol_handler": "NavigatorContentUtils",
    "downlink_max": "NetInfoDownlinkMax", "notification_image": "NotificationContentImage",
    "orientation_event": "OrientationEvent", "aria_notify": "AriaNotify", "aria_actions": "AriaActions",
    "accent_color": "CSSAccentColorKeyword", "speech_phrases": "WebSpeechRecognitionContext",
}  # fmt: skip
API_SET = (
    "the web API set of Chrome on {os} in this build (its runtime_enabled_features.json5, by the stock "
    "--enable-blink-features and --disable-blink-features), each API the device was captured with as it had it"
)
OWN_STATE = "its browser's own settings or state"
# macOS's system font file (SFNS.ttf: SF, ".SF NS") in the font library, under its fontconfig family name: a page
# cannot name it, the capture never lists it; system-ui and Chrome's BlinkMacSystemFont draw in it on a Mac, Safari's
# -apple-system on a Mac and an iPhone. Chrome: the stock --system-font-family names BlinkMacSystemFont
# (emulation.SYSTEM_FONT); WebKit: patch 0036's system font names alias it (webkit.apple_system_family). Safari has no
# BlinkMacSystemFont, Chrome no -apple-system (Google Chrome 158 on macOS 27.2 draws "16px -apple-system" in the
# standard font, Times in English, Hiragino Kaku Gothic ProN in Japanese, not SF, a family the device has not).
APPLE_SYSTEM_FONT = "System Font"
# The faces of macOS 27.2's default cascade lists (patch 0111, coretext_cascade: Chrome's fallback after the primary
# font walks them by name): system fonts every Mac has, some of which no capture's probe names (Noto Serif Myanmar,
# Kefa III, Khmer MN, Lao MN, Malayalam MN, Oriya MN, Sinhala MN, Kannada MN, Noto Sans Oriya, Noto Sans Zawgyi), so a
# Mac Chrome identity's set holds those the font library (or this Mac) has. PingFang: its own aliases (0099).
MAC_CASCADE_FAMILIES = (
    "Apple Chancery", "Apple Color Emoji", "Apple SD Gothic Neo", "Apple Symbols", "AppleMyungjo", "Ayuthaya",
    "Courier New", "Euphemia UCAS", "Galvji", "Geeza Pro", "Helvetica", "Hiragino Mincho ProN", "Hiragino Sans",
    "Hiragino Sans GB", "ITF Devanagari", "Kailasa", "Kannada MN", "Kefa III", "Khmer MN", "Khmer Sangam MN",
    "Kohinoor Bangla", "Kohinoor Devanagari", "Kohinoor Gujarati", "Kohinoor Telugu", "Kokonor", "Lao MN",
    "Lao Sangam MN", "Lucida Grande", "Malayalam MN", "Malayalam Sangam MN", "Menlo", "Monaco", "Mukta Mahee",
    "Noto Nastaliq Urdu", "Noto Sans Armenian", "Noto Sans Kannada", "Noto Sans Myanmar", "Noto Sans Oriya",
    "Noto Sans Zawgyi", "Noto Serif Myanmar", "Oriya MN", "STIX Two Math", "Sinhala MN", "Sinhala Sangam MN",
    "Snell Roundhand", "Songti SC", "Songti TC", "Tamil Sangam MN", "Thonburi", "Zapfino",
)  # fmt: skip
# Only these cascade names are outside the capture page's 554-family probe and its successors.
MAC_UNPROBED_CASCADE = (
    "Kannada MN", "Kefa III", "Khmer MN", "Lao MN", "Malayalam MN", "Noto Sans Oriya",
    "Noto Sans Zawgyi", "Noto Serif Myanmar", "Oriya MN", "Sinhala MN",
)  # fmt: skip
# Those of them iOS draws too (iOS 27.2 and 27.3: Ethiopic in Kefa III); its lists take another family for the rest
# (WebKit 0183's iosFamilies)
IOS_CASCADE = ("Kefa III", "Noto Sans Oriya", "Noto Sans Zawgyi")
# CoreText's hidden faces (a family beginning with a dot) of macOS 27.2's fallback (Chromium 0122, WebKit 0085, feature
# coretext_hidden: the tables' faces and Safari's CJK faces of a content language): CoreText
# draws text in them after the system font (.SF Hebrew, .ThonburiUI, ☝ in .Hiragino Kaku Gothic Interface) and after
# a cascade list without the character (Hebrew after a script face: .Arial Hebrew Desk Interface). No page can name one
# (Chrome and Safari refuse a dot; queryLocalFonts lists none). A Mac identity's set takes those its font library has:
# the user's own Mac files (lds fonts import). Not .Apple Color Emoji UI (fontconfig's emoji fallback would sort it
# with Apple Color Emoji; Safari's comes from that file) nor PingFang (hvgl: drawn only by CoreText).
MAC_HIDDEN_FACES = (
    ".Apple SD Gothic NeoI", ".Arial Hebrew Desk Interface", ".CJK Symbols Fallback HK", ".CJK Symbols Fallback SC",
    ".CJK Symbols Fallback TC", ".DecoType Nastaleeq Urdu UI", ".Geeza Pro Interface",
    ".Hiragino Kaku Gothic Interface", ".Hiragino Sans GB Interface", ".Keyboard", ".Lucida Grande UI", ".New York",
    ".Noto Nastaliq Urdu UI", ".SF Arabic",
    ".SF Armenian", ".SF Bangla", ".SF Camera", ".SF Compact", ".SF Devanagari", ".SF Georgian", ".SF Gujarati",
    ".SF Gurmukhi", ".SF Hebrew", ".SF Kannada", ".SF Malayalam", ".SF Odia", ".SF Tamil", ".SF Telugu", ".ThonburiUI",
)  # fmt: skip
# Safari's ui-rounded and ui-monospace faces (ui-serif's .New York is above): the Mac's SF NS Rounded and SF NS Mono,
# hidden families no page can name, in a Mac Safari identity's set where the library has them
MAC_SAFARI_DESIGN_FACES = (".SF NS Rounded", ".SF NS Mono")
# .PingFang UI SC, PingFangUI.ttc's hidden Text and Display faces: Han after the system font where the build takes them
# (Chromium 0129, WebKit 0101: coretext_pingfang_ui) and the user imported PingFangUI.ttc
MAC_PINGFANG_UI = ".PingFang UI SC"
# .PingFang UI TC and HK for a Safari identity whose build draws a traditional Chinese content language's Han in TC's
# Text face (WebKit 0105: coretext_cjk_language), and for a Chrome identity whose build draws what SC lacks (Ext B to
# Ext G) in TC's face, else HK's, as Chrome 158 on macOS 27.2 does (Chromium 0133: coretext_pingfang_regions)
MAC_PINGFANG_UI_REGIONS = (".PingFang UI TC", ".PingFang UI HK")
# macOS's stock families the capture page's probe never tries (emulation.coretext_names, macOS 27.2): no capture lists
# them, every such Mac has them (a page that loads Noto Sans Gunjala Gondi, Masaram Gondi and Noto Serif Yezidi finds
# them on a MacBook). macOS 26 and newer, whose sets were checked; one 26 had and 27.2 has not.
MAC_STOCK_SINCE = 26
MAC_STOCK_UNTIL = {"Noto Sans Canadian Aboriginal": 26}  # macOS 26.7.3 loads it, 27.2 has no file
APPLE_SYSTEM_ALIASES = {"blink": ("BlinkMacSystemFont",), "webkit": ("-apple-system",)}
# iOS ships no Times: CoreText draws the name (Safari's default and serif family) in Times New Roman, as an iPhone
# measures it (a font-preferences width test: 149.3125 px, Times New Roman's width; a Mac's Times: 147.5625)
IOS_FONT_NAMES = {"Times": "Times New Roman"}
# Safari draws these Windows names in its own Chinese families (WebKit's FontCache::platformAlternateFamilyName,
# FontCacheCoreText.cpp): reference Safari 27.2 finds SimSun and Microsoft JhengHei, where Chrome on the same MacBook
# finds neither. The Cocoa port does it itself; elsewhere the profile's fontconfig aliases them.
SAFARI_ALTERNATES = {
    "SimSun": "Songti SC",
    "\u5b8b\u4f53": "Songti SC",
    "MS MingLiU": "Songti TC",
    "\u5fae\u8edf\u65b0\u7d30\u660e\u9ad4": "Songti TC",
    "Microsoft JhengHei": "PingFang TC",
    "\u5fae\u8edf\u6b63\u9ed1\u9ad4": "PingFang TC",
    "\u9ed1\u4f53": "PingFang SC",
    "\u5fae\u8f6f\u96c5\u9ed1": "PingFang SC",
}
# Keys of the capture's global_keys whose presence one Blink runtime feature decides, the same in every platform's
# json5 status: Chrome turns them by field trial, so the device's own state is taken (emulation.API_FEATURES).
GLOBAL_KEY_APIS = (
    ("navigator", "globalPrivacyControl", "GlobalPrivacyControlApi"),
    ("document", "browsingTopics", "TopicsAPI"),
    # XSLT: off by default since Chrome 158 (XSLTSpecialTrial), on in a Chrome 157 by its seed or the XSLTEnabled policy
    ("window", "XSLTProcessor", "XSLT"),
    # Fenced frames: removed by a field trial that reached some Chromes of every version from 157 to 159
    # (emulation.chromium_flags: the browser's feature, not only Blink's)
    ("window", "HTMLFencedFrameElement", "FencedFrames"),
)
NO_API_TABLE = (
    "this build's lds-build.json has no blink_features table (an older build): the session has the API set "
    "of Chrome on Linux"
)
CONTACT_PROPERTIES = ["email", "name", "tel"]  # ContactsManager::GetProperties; with the extra properties two more
ANSWERS_REASON = (
    "what a page gets without a person (LDS patch 0040, --lds-api-platform): Bluetooth on, the share sheet, contact "
    "picker and device chooser dismissed, NFC asks, Digital Goods outside a Trusted Web Activity"
)


def answers_view(answers: Any) -> dict[str, Any] | None:
    """capabilities.answers as compared: a permission name only as valid or not ("TypeError"), not the state a person
    chose; NFC's state too, as its default is the platform's answer (prompt on Android)."""
    if not isinstance(answers, dict):
        return None
    return {
        k: v if not k.startswith("permission.") or k == "permission.nfc" or v == "TypeError" else "valid"
        for k, v in answers.items()
    }


# ---- the device's sensors, battery, link, cameras, voices and WebAuthn (patches 0044-0048) -------
NOT_CAPTURED_SC5 = "not captured on the device: capture it again with a current capture page (collector 1.4.0)"
SENSORS_REASON = (
    "the device's motion sensors as a phone lying at rest (synthetic: gravity, a magnetic field, a slow drift and "
    "sensor noise; patch 0044), or none as a desktop; compared by what a page can tell: the event stream, |g|, which "
    "values are null and which Generic Sensor classes deliver"
)
POSE_CLASS = "; its pose is a phone lying on a table (the capture holds it in a hand), from the profile's seed"
BATTERY_REASON = (
    "the device's battery at the session's start, discharging (or charging) at {rate:g} of a charge an hour"
)
BATTERY_MAINS = "the device on mains, full (what Chromium reports without a battery); the level stays"
BATTERY_CONDITIONS = "the level and state from the capture's conditions (no time estimates there: the class's)"
CONNECTION_REASON = "navigator.connection.type and downlinkMax of the device's link (patch 0045)"
FACING_REASON = (
    "which way the device's front camera looks (patch 0046): the session's camera (its base profile's) shows it; "
    "checked with the camera permission granted (camera names)"
)
VOICES_REASON = "the device's speechSynthesis.getVoices() in its order (patch 0047; speak() is silent)"
VOICES_HOST_HIDDEN = (
    "getVoices() is empty by design: this host's own voices (SAPI on Windows, AVSpeechSynthesizer on macOS) are never "
    "shown, they would name this machine, not the device (patch 0047: an empty list)"
)
VOICES_TRUNCATED = (
    "the capture's list is only Google's {n} network voices: Chrome on macOS lists them before the OS's own and the "
    "capture page (collector before 1.13.1) took it too early, so it is not the device's"
)
VOICES_CLASS = {"windows": "Chrome on a Windows in the profile's language (its speech pack's voices)",
                "macos": "Chrome on a Mac in the profile's language (macOS's voices in it)",
                "linux": "Google Chrome on Linux's (Google's network voices)"}  # fmt: skip
RECOGNITION_INFO = (
    "webkitSpeechRecognition hears nobody: error no-speech after 8 s, as on a device nobody talks to (patch 0047); a "
    "capture page cannot start recognition without the microphone prompt, so it is not compared"
)
WEBAUTHN_REASON = "what WebAuthn answers about the device without a person (patch 0048)"
GRAVITY = 9.80665
# A phone's rate of charge per hour: discharging with its screen on and a browser open, charging on a USB charger;
# a laptop's discharge.
CHARGE_RATE = {True: 0.5, False: emulation.PHONE_DISCHARGE}
LAPTOP_DISCHARGE = 0.1


def sensor_shape(v: Any) -> dict[str, Any] | None:
    """What a page can tell of capabilities.sensors: the devicemotion stream (60 Hz, once with nulls, or none), its
    interval, whether |g| is the earth's, which values are null and what each Generic Sensor class does."""
    if not isinstance(v, dict) or not isinstance(v.get("motion"), dict):
        return None
    m, o, a = v["motion"], v.get("orientation") or {}, v.get("absolute") or {}
    n = m.get("events") if isinstance(m.get("events"), int) else 0
    g = m.get("gravity")
    return {
        "motion": "stream" if n >= 10 else "once" if n >= 1 else "none",
        "interval": m.get("interval"),
        "gravity": abs(g - GRAVITY) < 0.5 if isinstance(g, int | float) else None,
        "rotation": bool(m.get("rotation")),
        "orientation": [bool(o.get(k)) for k in ("alpha", "beta", "gamma")],
        "absolute": bool(a.get("alpha")),
        "generic": v.get("generic") if isinstance(v.get("generic"), dict) else None,
    }


def predicted_sensors(s: Any, blocked: bool = False) -> dict[str, Any]:
    """sensor_shape of a session with these sensors (emulation.sensors): Chromium's pump fires 60 Hz (interval 16) when
    a sensor delivers, else one event with nulls; the Magnetometer class stays unexposed (a Chrome flag). `blocked`:
    the sensors permission denied (Vanadium's default): no reading, each class NotAllowedError."""
    types = set() if blocked else set(s.types)
    has = {"a": "accelerometer" in types, "g": "gyroscope" in types, "m": "magnetometer" in types}

    def ok(on: bool) -> str:
        return "reading" if on else "NotAllowedError" if blocked else "NotReadableError"

    return {
        "motion": "stream" if has["a"] else "once",
        "interval": 16,
        "gravity": True if has["a"] else None,
        "rotation": has["g"],
        "orientation": [has["a"] and has["g"], has["a"], has["a"]],
        "absolute": has["a"] and has["m"],
        "generic": {
            "Accelerometer": ok(has["a"]), "LinearAccelerationSensor": ok(has["a"]), "GravitySensor": ok(has["a"]),
            "Gyroscope": ok(has["g"]), "Magnetometer": "unsupported", "AbsoluteOrientationSensor": ok(has["m"]),
            "RelativeOrientationSensor": ok(has["a"] and has["g"]),
        },
    }  # fmt: skip


def battery_view(b: Any) -> dict[str, Any] | None:
    """What getBattery() resolved with, times as present (a number) or Infinity (None)."""
    if not isinstance(b, dict) or not _number(b.get("level")) or not 0 <= b["level"] <= 1:
        return None
    return {
        "charging": b.get("charging"),
        "level": round(float(b["level"]), 2),
        "charging_time": b.get("charging_time") is not None,
        "discharging_time": b.get("discharging_time") is not None,
    }


def predicted_battery(b: Any) -> dict[str, Any]:
    """battery_view of a session started with this battery (patch 0045's model at its start)."""
    full = b.charging and b.level >= 1
    return {
        "charging": b.charging,
        "level": round(b.level, 2),
        "charging_time": full or (b.charging and b.times and b.rate > 0),
        "discharging_time": not b.charging and b.times and b.rate > 0,
    }


def voices_view(v: Any) -> list[dict[str, Any]] | None:
    if not isinstance(v, list):
        return None
    return [{"name": x.get("name"), "lang": x.get("lang"), "local": x.get("local")} for x in v if isinstance(x, dict)]


def screen_details(value: Any, screen: dict[str, int] | None) -> list[ScreenDetail] | None:
    """The device's screens from the capture's display.screens (collector 1.12.0): several, one current (of the
    profile's screen size) and one primary; None otherwise."""
    if not isinstance(value, list) or len(value) < 2 or screen is None:
        return None
    try:
        out = [
            ScreenDetail(
                rect=ScreenArea(x=s["left"], y=s["top"], width=s["width"], height=s["height"]),
                avail=ScreenArea(x=s["avail_left"], y=s["avail_top"], width=s["avail_width"],
                                 height=s["avail_height"]),
                device_scale_factor=s["device_pixel_ratio"], color_depth=s["color_depth"],
                label=str(s.get("label") or ""), internal=s.get("internal") is True,
                primary=s.get("primary") is True, current=s.get("current") is True,
            )
            for s in value
        ]  # fmt: skip
    except (KeyError, TypeError, ValidationError):
        return None
    current = [s.rect for s in out if s.current]
    ok = len(current) == 1 and sum(s.primary for s in out) == 1 and len(out) <= 8
    return out if ok and (current[0].width, current[0].height) == (screen["width"], screen["height"]) else None


def screens_view(details: list[ScreenDetail]) -> list[dict[str, Any]]:
    """What a page's display.screens shows of `details` (the capture page's shape)."""
    return [
        {"left": s.rect.x, "top": s.rect.y, "width": s.rect.width, "height": s.rect.height, "avail_left": s.avail.x,
         "avail_top": s.avail.y, "avail_width": s.avail.width, "avail_height": s.avail.height,
         "device_pixel_ratio": s.device_scale_factor, "color_depth": s.color_depth, "label": s.label,
         "internal": s.internal, "primary": s.primary, "current": s.current}
        for s in details
    ]  # fmt: skip


def system_fonts_view(fonts: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{keyword: {family, size}}: the capture page's fonts.system_keywords of the SystemFonts a launch passes."""
    return {k: {"family": f.family, "size": f.size} for k, f in sorted(fonts.items())}


CAMERA_MODES_REASON = (
    "the device's camera modes as the capture measured them (getUserMedia's default first, the ladder's native "
    "modes, the largest size, the top frame rate): a Chromium file camera offers them (patch 0067), a WebKit "
    "session's camera too (0062)"
)
CAMERA_DEFAULT_REASON = (
    "getUserMedia({video: true}) before any constraint: the engine picks it among the device's modes (Chrome's "
    "640x480 at 30 fps where the device offers it), so it is the first mode of the file camera (patch 0067)"
)
CAMERA_PHOTO_REASON = (
    "the device camera's controls as the capture read them: getCapabilities() and getSettings() (Chrome: exposure, "
    "ISO, focus, white balance, color temperature, zoom with Android's pan-tilt-zoom grant, torch; Safari: zoom, "
    "focus distance, white balance, torch, background blur, power efficiency) and getPhotoCapabilities() (red eye "
    "reduction, a phone's photo sizes, fill light; a laptop's photo is its track's size), a Chromium file camera's "
    "(patch 0096) or a WebKit session's camera (0079); applyConstraints() takes values within them and getSettings() "
    "shows them; the settings are those the device had then, not live"
)
MEDIA_TYPES_REASON = (
    "the 58 MIME types (their hash): canPlayType, MediaSource and MediaRecorder answers, which the device's codecs "
    "(patches 0049, 0051, 0058), extra MimeUtil containers (patch 0134, audio/3gpp) and MediaRecorder AAC (Chrome's "
    "platform encoder on macOS, Windows and Android; this Linux build's FFmpeg one, patch 0097) decide"
)


def facing_view(devices: Any) -> Any:
    """The way the page's first named camera looks among enumerateDevices() (a session has its base profile's one
    camera; labels need the camera permission); None without a named camera."""
    cams = devices if isinstance(devices, list) else []
    return next((d.get("facing") for d in cams if isinstance(d, dict) and d.get("kind") == "videoinput"
                 and d.get("label")), None)  # fmt: skip


WHITE_BALANCE = ("manual", "single-shot", "continuous")


def _cameras(value: Any, default: Any = None) -> list[dict[str, Any]]:
    """The captured cameras of capabilities.camera_modes, the first one with capabilities.camera_default's
    getUserMedia({video: true}) settings, capabilities and photo state (capture page 7) as "default"."""
    if not isinstance(value, dict):
        return []
    main: dict[str, Any] = value["main"] if isinstance(value.get("main"), dict) else {}
    others = [c for c in value.get("cameras") or [] if isinstance(c, dict) and not c.get("same_as_main")]
    if isinstance(default, dict) and isinstance(default.get("settings"), dict) and \
            default.get("label") in (None, main.get("label")):  # fmt: skip
        main = {**main, "default": default}
    return [main, *others]


def _portrait(cam: dict[str, Any], unknown: bool = False) -> bool:
    """The screen was upright when the camera's sizes were read (camera_default's or the camera's own orientation;
    `unknown` where the capture has neither)."""
    first = cam["default"] if isinstance(cam.get("default"), dict) else {}
    so = cam.get("screen_orientation") or first.get("screen_orientation")
    return str(so.get("type") or "").startswith("portrait") if isinstance(so, dict) else unknown


def _frames_turned(main: dict[str, Any]) -> bool:
    """The first camera's ladder frames came turned (a 640x480 mode's as 480x640): the phone was upright, for a capture
    without the screen's orientation (collector before 1.13.2)."""
    for step in main.get("ladder") or []:
        s = step.get("settings") if isinstance(step, dict) else None
        m = step.get("measured") if isinstance(step, dict) else None
        if (
            isinstance(s, dict)
            and isinstance(m, dict)
            and s.get("width") != s.get("height")
            and all(_number(x) for x in (s.get("width"), s.get("height"), m.get("video_width"), m.get("video_height")))
        ):
            return bool((s["width"] > s["height"]) != (m["video_width"] > m["video_height"]))
    return False


def _unturned(s: dict[str, Any]) -> dict[str, Any]:
    """A turned frame's settings as the camera's mode (landscape)."""
    w, h = s.get("width"), s.get("height")
    return {**s, "width": h, "height": w} if _number(w) and _number(h) and h > w else s


def camera_modes(value: Any, os_family: Any = None, default: Any = None) -> dict[str, dict[str, Any]]:
    """Each captured camera's modes by its label (capture page 6, capabilities.camera_modes: the first camera's
    settings, capabilities and resolution ladder, the others' settings and capabilities; page 7's camera_default, the
    first camera's getUserMedia({video: true}): `default`): "modes" [[w, h, fps], ...], its default first, then
    its settings and what it gave over the ladder (Chrome's own modes: resizeMode none), the slower 4:3 size a first
    open scaled beside a faster native one of its size implies, then its capabilities' largest size where no mode
    reaches it (at 30 fps) and its top rate at its smallest size where no mode has it;
    "zoom" (its maximum), "white_balance", "torch". An iPhone's or iPad's first camera giving portrait settings is
    "rotated": its sensor's modes are the landscape ones (WebKit 0062). An Android phone in portrait turns its frames
    (patch 0110 does too): a size read once frames came (a camera's settings, the default's) is the mode's turned,
    the ladder's (read at applyConstraints(), from the format) is not."""
    out: dict[str, dict[str, Any]] = {}
    cams = _cameras(value, default)
    turned = bool(cams) and _frames_turned(cams[0])
    for cam in cams:
        first = cam is cams[0]
        label, s, caps = cam.get("label"), cam.get("settings"), cam.get("capabilities") or {}
        if not isinstance(label, str) or not label or not isinstance(s, dict) or not isinstance(caps, dict):
            continue
        if os_family == "android" and _portrait(cam, turned):
            s = _unturned(s)
            if isinstance(cam.get("default"), dict):
                cam = {**cam, "default": {**cam["default"], "settings": _unturned(cam["default"]["settings"])}}
        modes: list[list[Any]] = []

        def add(st: dict[str, Any], modes: list[list[Any]] = modes) -> None:
            w, h, fps = st.get("width"), st.get("height"), st.get("frameRate")
            if st.get("resizeMode") == "crop-and-scale":  # scaled from another mode: not one of the camera's
                return
            if all(isinstance(x, int | float) and not isinstance(x, bool) and x > 0 for x in (w, h, fps)):
                mode = [max(2, int(w) & ~1), max(2, int(h) & ~1), round(min(float(fps), 120.0), 2)]  # type: ignore[arg-type]
                if mode not in modes and mode[2] >= 1:
                    modes.append(mode)

        if isinstance(cam.get("default"), dict):
            add(cam["default"]["settings"])
        steps = [st for step in cam.get("ladder") or [] if first and isinstance(step, dict)
                 if isinstance(st := step.get("settings"), dict)]  # fmt: skip
        # the first track asked 30 fps: a size the ladder (60 fps asked) shows faster was slowed, not a mode of the
        # camera (Blink keeps a faster native size and lowers its rate: resizeMode "none")
        faster = any(st.get("width") == s.get("width") and st.get("height") == s.get("height")
                     and _number(st.get("frameRate")) and _number(s.get("frameRate"))
                     and st["frameRate"] > s["frameRate"] and st.get("resizeMode") != "crop-and-scale"
                     for st in steps)  # fmt: skip
        if not faster:
            add(s)
        for st in steps:
            add(st)
        # ...yet scaled from another: Android's Chrome lists each Camera2 size once, at its top rate, and Blink's tie
        # break (NativeFitness: the native size and rate nearest the ideal) took a slower size above it and cropped it.
        # A Pixel 9a's front camera: 1280x720@30 crop-and-scale beside its 1280x720@60; its 4:3 sizes run at 30.
        # shortcut: the capture has the answer, not that size (1280x960 and 1440x1080 answer alike): the camera's
        # 4:3 size at that width; a collector that lists the native sizes (resizeMode "none" probes) would name it
        if faster and s.get("resizeMode") == "crop-and-scale" and s["height"] * 4 != s["width"] * 3:
            add({"width": s["width"], "height": s["width"] * 3 / 4, "frameRate": s["frameRate"]})
        cw, ch = (caps.get("width") or {}).get("max"), (caps.get("height") or {}).get("max")
        top = (caps.get("frameRate") or {}).get("max")
        if modes and isinstance(cw, int) and isinstance(ch, int) and cw > max(m[0] for m in modes) \
                and ch > max(m[1] for m in modes):  # fmt: skip
            add({"width": min(cw, 8192), "height": min(ch, 8192), "frameRate": 30})
        if not modes:
            continue
        if isinstance(top, int | float) and top > max(m[2] for m in modes):  # its top rate: at its smallest size
            w, h, _ = min(modes, key=lambda m: m[0] * m[1])
            add({"width": w, "height": h, "frameRate": top})
        entry: dict[str, Any] = {}
        if first and os_family in ("ios", "ipados") and modes[0][1] > modes[0][0]:
            modes = [[h, w, fps] for w, h, fps in modes]  # the sensor's landscape modes, given portrait
            entry["rotated"] = True
        entry["modes"] = modes[:32]
        zoom = (caps.get("zoom") or {}).get("max")
        if isinstance(zoom, int | float) and zoom > 1:
            entry["zoom"] = float(min(zoom, 100))
        balance = [m for m in caps.get("whiteBalanceMode") or [] if m in WHITE_BALANCE]
        if balance:
            entry["white_balance"] = balance
        if "torch" in caps or "torch" in s:
            entry["torch"] = True
        out[label] = entry
    return out


def camera_default_view(value: Any) -> dict[str, Any] | None:
    """capabilities.camera_default's size and rate (capture page 7): what getUserMedia({video: true}) gave."""
    s = value.get("settings") if isinstance(value, dict) else None
    return {k: s.get(k) for k in ("width", "height", "frameRate")} if isinstance(s, dict) else None


CAMERA_UNTURNED = (
    "the phone was upright: Chrome on Android turns its camera's frames to the screen (a 640x480 mode's come 480x640), "
    "which this Chromium build's file camera does not (patch 0110, feature camera_rotation)"
)
CAMERA_ANSWERS_REASON = (
    "what the first camera answered each request of the capture page, native or scaled (resizeMode): the first "
    "1280x720@30 open, the ladder's 640x480 to 3840x2160 at 60, getUserMedia({video: true}); the session's file camera "
    "answers by Chromium's own selection over the device's modes (patch 0067). Where the first open was scaled beside "
    "a faster native mode of that size (a Pixel 9a front camera: 1280x720@30 crop-and-scale beside 1280x720@60), "
    "the phone's camera has a slower, larger size Blink preferred and cropped (Android lists each size once, at its "
    "top rate): the modes carry the camera's 4:3 size at that width"
)
CAMERA_CONTESTED = (
    "another active stream held the camera open while the ladder ran (Chromium restricts "
    "GetAvailableVideoInputDeviceFormats to the in-use format): {detail}; the session's uncontested file camera "
    "answers by Chromium's selection over the camera's native modes (capabilities.camera_modes)"
)
CAMERA_CONTESTED_ALT = "capture the device again with no other tab or app using its camera"


def _fitness_num(val: float, ideal: float) -> float:
    return 0.0 if val == ideal else abs(val - ideal) / max(abs(val), abs(ideal))


def camera_ladder_contested(value: Any, os_family: Any = None, default: Any = None) -> str | None:
    """Why the captured resolution ladder contradicts Chromium's SelectSettingsVideoDeviceCapture over an uncontested
    camera (None when consistent): another active stream held the camera open so GetDeviceFormatInUse locked
    applyConstraints() to that one format. Checks only against native modes directly observed in the same capture
    (resizeMode != 'crop-and-scale'), so a missing mode or selection mismatch stays visible."""
    main = value.get("main") if isinstance(value, dict) else None
    if not isinstance(main, dict):
        return None
    ladder = main.get("ladder") or []
    if not isinstance(ladder, list) or not ladder:
        return None
    label = main.get("label")
    cam = {**main, "default": default} if isinstance(default, dict) and default.get("label") in (None, label) else main
    unturn = os_family == "android" and _portrait(cam, _frames_turned(main))
    native: list[tuple[int, int, float]] = []

    def add_native(st: Any, turn: bool = False) -> None:
        if not isinstance(st, dict) or st.get("resizeMode") == "crop-and-scale":
            return
        w, h, fps = st.get("width"), st.get("height"), st.get("frameRate")
        if _number(w) and _number(h) and _number(fps) and w > 0 and h > 0 and fps > 0:
            iw, ih = (int(h), int(w)) if turn and h > w else (int(w), int(h))
            mode = (iw, ih, float(fps))
            if mode not in native:
                native.append(mode)

    add_native(main.get("settings"), unturn)
    if "default" in cam:
        add_native(cam["default"].get("settings"), unturn)
    for step in ladder:
        if isinstance(step, dict):
            add_native(step.get("settings"))
    if not native:
        return None
    for step in ladder:
        if not isinstance(step, dict):
            continue
        req = str(step.get("requested") or "")
        m = re.fullmatch(r"(\d+)x(\d+)@(\d+(?:\.\d+)?)", req)
        st = step.get("settings")
        if not m or not isinstance(st, dict):
            continue
        iw, ih, ifps = int(m.group(1)), int(m.group(2)), float(m.group(3))
        aw, ah, afps, arm = st.get("width"), st.get("height"), st.get("frameRate"), st.get("resizeMode")
        if not (_number(aw) and _number(ah) and _number(afps)):
            continue
        obs_fit = _fitness_num(float(aw), iw) + _fitness_num(float(ah), ih) + _fitness_num(float(afps), ifps)
        for mw, mh, mfps in native:
            out_fps = min(mfps, ifps)
            no_re = _fitness_num(mw, iw) + _fitness_num(mh, ih) + _fitness_num(out_fps, ifps)
            re_fit = _fitness_num(min(mw, iw), iw) + _fitness_num(min(mh, ih), ih) + _fitness_num(out_fps, ifps)
            if min(no_re, re_fit) + 1e-6 < obs_fit:
                return (
                    f"{req} answered {int(aw)}x{int(ah)}@{afps:g} ({arm}) "
                    f"despite observed native mode {mw}x{mh}@{mfps:g}"
                )
            if arm == "crop-and-scale" and mw == aw and mh == ah and out_fps >= afps - 1e-6 and no_re <= obs_fit + 1e-6:
                return (
                    f"{req} answered {int(aw)}x{int(ah)}@{afps:g} crop-and-scale "
                    f"despite observed native mode {mw}x{mh}@{mfps:g}"
                )
    return None


def camera_answers(value: Any, default: Any = None) -> dict[str, Any] | None:
    """The first camera's answers as [width, height, frameRate, resizeMode]: "main" its first open, "ladder" each
    applyConstraints() of the resolution ladder (None where it failed), "default" getUserMedia({video: true})."""
    main = value.get("main") if isinstance(value, dict) else None
    if not isinstance(main, dict) or not isinstance(main.get("settings"), dict):
        return None

    def answer(s: Any) -> list[Any] | None:
        return [s.get(k) for k in ("width", "height", "frameRate", "resizeMode")] if isinstance(s, dict) else None

    ladder = [answer(step.get("settings")) if isinstance(step, dict) else None for step in main.get("ladder") or []]
    first = default.get("settings") if isinstance(default, dict) else None
    return {"main": answer(main["settings"]), "ladder": ladder, "default": answer(first)}


# Patch 0096: the ImageCapture fields of a camera track (MediaTrackCapabilities, MediaTrackSettings by their Web names)
PHOTO_MODES = ("whiteBalanceMode", "exposureMode", "focusMode")
PHOTO_RANGES = ("exposureCompensation", "exposureTime", "colorTemperature", "iso", "brightness", "contrast",
                "saturation", "sharpness", "focusDistance", "zoom")  # fmt: skip
METERING = ("none", "manual", "single-shot", "continuous")
# WebKit's own camera controls (Safari's getCapabilities()): lists of booleans, which Chromium's ImageCapture lacks
PHOTO_FLAGS = ("backgroundBlur", "powerEfficient")
# What WebKit 0079 gives a camera (LDS_CAPTURE_LIST "controls"); its settings: the values a track opens with
WEBKIT_CONTROLS = ("zoom", "focusDistance", "whiteBalanceMode", "torch", *PHOTO_FLAGS)
WEBKIT_OPENS = ("whiteBalanceMode", "zoom", "torch")


def _number(x: Any) -> TypeGuard[int | float]:
    return isinstance(x, int | float) and not isinstance(x, bool) and abs(x) <= 1e100


def _photo_range(r: Any) -> dict[str, Any] | None:
    """{min, max, step} as captured; Safari leaves out a bound it has none of (an iPhone's focusDistance: min only)."""
    if not isinstance(r, dict) or not _number(r.get("min")) or ("max" in r and not _number(r["max"])):
        return None
    out = {"min": r["min"], **({"max": r["max"]} if "max" in r else {})}
    if "max" in out and out["min"] > out["max"]:
        return None
    if _number(r.get("step")) and r["step"] >= 0:
        out["step"] = r["step"]
    return out


def photo_state(cam: Any) -> dict[str, Any] | None:
    """A captured camera's controls as a page reads them: getCapabilities() and getSettings() of the ImageCapture
    fields (Chrome: exposure, ISO, focus, white balance, colour temperature, zoom, torch; Safari: zoom, focus distance,
    white balance, torch, background blur, power efficiency) and, where the capture page read them, ImageCapture's
    photo capabilities ("photo", page 7: red eye reduction, a phone's photo sizes, fill light). A photo size is the
    device's range (a phone's) or, min equal to max, the track's (a Mac's, which follows the track: not passed). None
    without any of them."""
    if not isinstance(cam, dict):
        return None
    photo = cam.get("photo")
    pc = photo.get("capabilities") if isinstance(photo, dict) else None
    caps = cam["capabilities"] if isinstance(cam.get("capabilities"), dict) else {}
    s = cam["settings"] if isinstance(cam.get("settings"), dict) else {}
    out_caps: dict[str, Any] = {}
    out_settings: dict[str, Any] = {}
    for k in PHOTO_MODES:
        modes = caps.get(k)
        if isinstance(modes, list) and 0 < len(modes) <= 4 and all(m in METERING for m in modes):
            out_caps[k] = modes
            if k in s and s[k] in METERING:
                out_settings[k] = s[k]
    for k in PHOTO_RANGES:
        if (r := _photo_range(caps.get(k))) is not None:
            out_caps[k] = r
            if _number(s.get(k)):
                out_settings[k] = s[k]
    if isinstance(caps.get("torch"), bool):
        out_caps["torch"] = caps["torch"]
        if isinstance(s.get("torch"), bool):
            out_settings["torch"] = s["torch"]
    for k in PHOTO_FLAGS:
        flags = caps.get(k)
        if isinstance(flags, list) and 0 < len(flags) <= 2 and all(isinstance(f, bool) for f in flags):
            out_caps[k] = flags
            if isinstance(s.get(k), bool):
                out_settings[k] = s[k]
    image: dict[str, Any] = {}
    pc = pc if isinstance(pc, dict) else {}
    if pc.get("redEyeReduction") in ("never", "always", "controllable"):
        image["redEyeReduction"] = pc["redEyeReduction"]
    w, h = _photo_range(pc.get("imageWidth")), _photo_range(pc.get("imageHeight"))
    if w and h and "max" in w and "max" in h and (w["min"] < w["max"] or h["min"] < h["max"]):
        image |= {"imageWidth": w, "imageHeight": h}
    fill = pc.get("fillLightMode")
    if isinstance(fill, list) and 0 < len(fill) <= 4 and all(m in ("off", "auto", "flash") for m in fill):
        image["fillLightMode"] = fill
    got = {"capabilities": out_caps, "settings": out_settings, "photo": image}
    return {k: x for k, x in got.items() if x} or None


def chromium_photo(state: dict[str, Any]) -> dict[str, Any] | None:
    """Patch 0096's "photo" of a camera's state (photo_state): ImageCapture's fields only, ranges with both bounds (its
    parser refuses the rest, and the browser would not start); None when nothing is left."""
    caps = {k: x for k, x in (state.get("capabilities") or {}).items()
            if k not in PHOTO_FLAGS and (not isinstance(x, dict) or "max" in x)}  # fmt: skip
    settings = {k: x for k, x in (state.get("settings") or {}).items() if k in caps}
    got = {"capabilities": caps, "settings": settings, "photo": state.get("photo") or {}}
    return {k: x for k, x in got.items() if x} or None


def webkit_photo(state: dict[str, Any]) -> dict[str, Any] | None:
    """What a WebKit session shows of a camera's state (photo_state) with patch 0079: Safari's controls; ImageCapture's
    photo capabilities stay WebKit's own (the track's sizes)."""
    caps = {k: x for k, x in (state.get("capabilities") or {}).items() if k in WEBKIT_CONTROLS}
    settings = {k: x for k, x in (state.get("settings") or {}).items() if k in WEBKIT_CONTROLS}
    got = {"capabilities": caps, "settings": settings}
    return {k: x for k, x in got.items() if x} or None


def camera_photos(value: Any, default: Any = None) -> dict[str, dict[str, Any]]:
    """Each captured camera's controls and photo state by its label (photo_state): the first camera's from
    camera_default, the others' from camera_modes.cameras[] (capture page 7); a capture before page 7 has the first
    camera's from camera_modes.main."""
    out: dict[str, dict[str, Any]] = {}
    for cam in _cameras(value, default):
        label = cam.get("label")
        state = photo_state(cam["default"] if isinstance(cam.get("default"), dict) else cam)
        if isinstance(label, str) and label and state is not None:
            out[label] = state
    return out


def camera_controls(value: Any, default: Any = None) -> dict[str, dict[str, Any]]:
    """WebKit 0079's LDS_CAPTURE_LIST "controls" of each captured camera by its label: webkit_photo's capabilities
    (ranges as {min[, max]}: WebKit keeps no step; zoom needs both bounds), "facingMode" where the camera listed one
    (a Mac's lists none: it gets none), and the settings a track opens with that the capabilities allow."""
    out: dict[str, dict[str, Any]] = {}
    for cam in _cameras(value, default):
        label, raw = cam.get("label"), cam["default"] if isinstance(cam.get("default"), dict) else cam
        caps_in = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}
        if not isinstance(label, str) or not label or not caps_in:
            continue
        shown = webkit_photo(photo_state(raw) or {}) or {}
        caps = {k: ({n: x[n] for n in ("min", "max") if n in x} if isinstance(x, dict) else x)
                for k, x in (shown.get("capabilities") or {}).items()}  # fmt: skip
        zoom, focus = caps.get("zoom"), caps.get("focusDistance")
        if zoom is not None and not ("max" in zoom and 0 < zoom["min"] <= zoom["max"] <= 100):
            caps.pop("zoom")  # 0079 takes a zoom of both bounds within (0, 100]
        if focus is not None and focus["min"] < 0:
            caps.pop("focusDistance")
        if isinstance(caps_in.get("facingMode"), list) and caps_in["facingMode"]:
            caps["facingMode"] = [f for f in caps_in["facingMode"] if isinstance(f, str)][:4]
        now = shown.get("settings") or {}
        settings: dict[str, Any] = {}
        if now.get("whiteBalanceMode") in (caps.get("whiteBalanceMode") or []):
            settings["whiteBalanceMode"] = now["whiteBalanceMode"]
        if "zoom" in caps and _number(now.get("zoom")) and caps["zoom"]["min"] <= now["zoom"] <= caps["zoom"]["max"]:
            settings["zoom"] = now["zoom"]
        if isinstance(now.get("torch"), bool) and (caps.get("torch") is True or not now["torch"]):
            settings["torch"] = now["torch"]
        out[label] = {"capabilities": caps, **({"settings": settings} if settings else {})}
    return out


MIC_MODES_REASON = (
    'the device microphone\'s channels (channelCount up to 2 on a Pixel 9a) and echo cancellation modes: "all" with '
    "the platform's echo canceller (a Mac's, an Android phone's), no \"remote-only\" on Android (patch 0098)"
)


def microphone_view(value: Any) -> dict[str, Any] | None:
    """capabilities.microphone_modes' channel count range and echo cancellation modes (the capture page's microphone
    track: getCapabilities())."""
    caps = value.get("capabilities") if isinstance(value, dict) else None
    if not isinstance(caps, dict) or not isinstance(caps.get("echoCancellation"), list):
        return None
    return {"channelCount": caps.get("channelCount"), "echoCancellation": caps["echoCancellation"]}


# Extra MimeUtil containers a Chromium-based browser registers beyond upstream Chromium (patch 0134)
EXTRA_MEDIA_CONTAINERS = ("audio/3gpp",)


def media_containers_of(value: Any) -> list[str]:
    """Extra MimeUtil containers supported by canPlayType in capabilities.media_type_answers (e.g. audio/3gpp on Edge on
    Windows; MediaSource and MediaRecorder stay false)."""
    if not isinstance(value, dict):
        return []
    answers = value.get("answers")
    if isinstance(answers, dict):
        return [
            c
            for c in EXTRA_MEDIA_CONTAINERS
            if isinstance(a := answers.get(c), dict) and (a.get("audioSupport") or a.get("videoSupport"))
        ]
    kept = value.get("kept")
    return [c for c in EXTRA_MEDIA_CONTAINERS if isinstance(kept, list) and c in kept]


def media_types_view(value: Any) -> dict[str, Any] | None:
    """capabilities.media_type_answers' hash and the types it kept."""
    if not isinstance(value, dict) or not isinstance(value.get("hash"), str):
        return None
    return {"hash": value["hash"], "kept": value.get("kept")}


def webauthn_view(w: Any) -> dict[str, Any] | None:
    if not isinstance(w, dict) or not isinstance(w.get("uvpaa"), bool):
        return None
    return {"uvpaa": w["uvpaa"], "conditional": w.get("conditional"), "capabilities": w.get("capabilities")}


# ---- the device's media support, display and platform UI (patch 0049) -------------------------
NOT_CAPTURED_SC8 = "not captured on the device: capture it again with a current capture page (collector 1.5.0)"
# What this Linux build decodes, by media::GetCodecName: no HEVC, AC-3, E-AC-3 or Dolby Vision decoder
BUILD_CODECS = frozenset({"h264", "vp8", "vp9", "av1", "theora", "aac", "mp3", "opus", "vorbis", "flac", "pcm"})


def build_codecs(features: Any) -> frozenset[str]:
    """The codecs this build decodes itself: HEVC too with patch 0058 (hevc_software: FFmpeg's HEVC decoder, which a
    session of a device with HEVC gets through --lds-hevc-decoder, emulation.hevc_software)."""
    return (BUILD_CODECS | {"hevc"}) if "hevc_software" in features else BUILD_CODECS


CODEC_PREFIXES = (
    ("avc1", "h264"), ("avc3", "h264"), ("hvc1", "hevc"), ("hev1", "hevc"), ("dvh", "dolbyvision"),
    ("dva", "dolbyvision"), ("vp8", "vp8"), ("vp09", "vp9"), ("vp9", "vp9"), ("av01", "av1"), ("mp4a.40.34", "mp3"),
    ("mp4a.6b", "mp3"), ("mp4a", "aac"), ("opus", "opus"), ("vorbis", "vorbis"), ("flac", "flac"), ("ac-3", "ac3"),
    ("ec-3", "eac3"), ("theora", "theora"),
)  # fmt: skip
CONTAINER_CODECS = {"audio/mpeg": "mp3", "audio/flac": "flac", "audio/aac": "aac", "audio/wav": "pcm"}
CODECS_REASON = (
    "the types the device supports among this build's codecs; the codecs it lacks answer no everywhere a page asks "
    "(canPlayType, MediaSource, MediaCapabilities, WebCodecs: patch 0049 --lds-codecs-deny)"
)
NO_DECODER = (
    "this Linux build has no decoder for {types}: a page sees them unsupported (HEVC: a build with patch 0058, "
    "feature hevc_software)"
)
MEDIA_CAPS_REASON = (
    "MediaCapabilities.decodingInfo() smooth and powerEfficient per codec as the device answers (every resolution "
    "alike) and WebCodecs prefer-hardware where it has a hardware decoder, decoded by this build (patch 0049)"
)
# Every Chromium identity blocks protected content unless its profile allows it
EME_BLOCKED = (
    "protected content blocked by decision, as in a Chrome whose user chose \"Don't allow sites to "
    'use content protection services" (Android: "Protected content: Blocked"): Widevine is rejected, Clear Key plays'
)
EME_DEVICE_HAD = "; the device's Chrome had Widevine ({levels})"
# the key systems the capture page asks for (capture/src/core/collect/system.ts)
EME_KEYS = ("com.widevine.alpha", "com.microsoft.playready.recommendation", "com.apple.fps", "org.w3.clearkey")
EME_ALLOW_ALT = (
    "environment.enable_widevine true in a new profile: DRM video plays; this host's CDM names its own system in every "
    "license request and, where Google's Chrome is VMP-signed (Windows, macOS), carries no VMP data (pages read it)"
)
OUTPUT_LATENCY_REASON = (
    "AudioContext.outputLatency once the context has rendered (0 before): the device's, the delay the engine's "
    "silent output reports (Chromium patch 0085, WebKit 0076's LDS_AUDIO_OUTPUT_LATENCY); Chrome rounds it to 8 ms "
    "steps (1 ms once the page has the microphone permission), so the session may differ by one step"
)
DISPLAY_REASON = "the device's display for CSS (color-gamut, dynamic-range; patch 0049)"
SYSTEM_COLORS_REASON = "the device's CSS system colors in its light and dark schemes (patch 0049)"
ROTATION_REASON = "screen.orientation.angle at the start (patch 0041, --lds-screen-rotation)"
REDUCED_MOTION_DEFAULT = "not captured: no-preference, a device's default, not this host's (an RDP session's reduce)"
COLOR_SCHEME_REASON = "the device's light or dark appearance ({how}), not this host's"
SINGLE_SCREEN = "one screen whatever this host's monitors, no change event from them (patch 0041 with --lds-screen)"
SCREENS_REASON = "the device's screens as getScreenDetails() reported them (patch 0041, --lds-screens)"
X11_ORIGIN = (
    "the device's %s is left of or above its primary screen, which an X screen cannot hold (it starts at 0,0): "
    "on this Linux host the page would see the window at 0,0 and 0x0, outside its screen; it sees one screen at 0,0 "
    "with the window on it instead"
)
X11_ORIGIN_ELSEWHERE = "run the profile on a Windows or macOS host, which places windows at negative coordinates"
SYSTEM_FONTS_REASON = "font: menu, status-bar, small-caption... as Chrome on Windows computes them (patch 0033)"
LIBRARY_ONLY = "the font library (a device of another OS than this host's takes no font of this host)"
LIBRARY_FETCH = "; `lds fonts fetch` brings the open families, `lds fonts import-system` a licensed machine's own"
SCROLLBAR_REASON = "the room a classic scrollbar takes: overlay ones take none (stock OverlayScrollbar)"
SCROLLBAR_WIDTH = "; the device's classic scrollbar is {seen} px, this build's (Chromium's Fluent scrollbar) 15"
EDITING_REASON = "Blink's editing behaviour of the presented platform (stock editingBehaviorType): Selection.modify"
# Selection.modify() of the capture page's editing probe under each Blink editing behaviour (measured in Chromium 157)
EDITING_PROBE: dict[str, dict[str, Any]] = {
    "mac": {"word": 5, "boundary": [0, 11]},
    "win": {"word": 6, "boundary": [6, 0]},
    **{k: {"word": 5, "boundary": [6, 0]} for k in ("unix", "android", "chromeos")},
}
CHROME_REASON = (
    "window.chrome as the platform's Chrome has it (Chrome on Android: no chrome.app, patch 0049; other browsers there "
    "as captured, patch 0193)"
)
# Permissions policy features the capture page's own header may deny (capture/server/server.py), and `unload`, which
# Chrome itself is taking away from every page.
PAGE_DENIED = frozenset(("camera", "geolocation", "hid", "microphone", "payment", "serial", "unload", "usb"))
BARCODE_REASON = (
    "BarcodeDetector.getSupportedFormats() as the device answers (patch 0049); detect() decodes those formats with "
    "zxing-cpp and answers as the device's detector, class (patch 0061)"
)
NO_BARCODE_DECODER = (
    "BarcodeDetector.getSupportedFormats() as the device answers; this build has no barcode decoder (patch 0061), so "
    "detect() finds no barcode in any image (patch 0049)"
)
XR_REASON = (
    "navigator.xr.isSessionSupported() as the device answers; requestSession() for an immersive mode still rejects "
    "here (no XR runtime; patch 0049)"
)
HEAP_REASON = (
    "V8's heap limit (performance.memory.jsHeapSizeLimit) from the device's memory (the memory V8 sized the captured "
    "limit from, else navigator.deviceMemory, at most 8 GiB) and its platform's formula (patch 0049); Chrome buckets "
    "the value, compared within 10 %"
)
ICU_REASON = (
    "Intl's locale data: Chrome on Android's ICU data for an Android device (patch 0049), this build's for the others; "
    "the device's Chrome version may ship other data"
)
WHEEL_INFO = (
    "pixels one wheel notch scrolls on the X display (patch 0049 --lds-wheel; a Mac's accelerated tenth of a line: "
    "patch 0052 --lds-wheel=mac; the live view and DevTools pass their own deltas); a session's capture page has no "
    "wheel to turn, so it is not compared here"
)


def codec_of(mime: str) -> str | None:
    """media::GetCodecName of a capture's MIME type (its codecs parameter, else its container), None: unknown."""
    m = re.search(r'codecs="?([^",]+)', mime)
    if m is None:
        return CONTAINER_CODECS.get(mime.split(";")[0].strip().lower())
    c = m.group(1).strip().lower()
    return next((name for prefix, name in CODEC_PREFIXES if c.startswith(prefix)), None)


def media_caps_view(v: Any) -> dict[str, Any] | None:
    """capabilities.media_caps per codec: supported, smooth, power_efficient, hardware (None: no answer)."""
    if not isinstance(v, dict):
        return None
    keys = ("supported", "smooth", "power_efficient", "hardware")
    return {c: {k: x.get(k) is True for k in keys} if isinstance(x, dict) else None for c, x in v.items()}


# RTCRtpSender/Receiver.getCapabilities('video') entries the engine adds to every codec list itself
WEBRTC_ENGINE_CODECS = frozenset({"rtx", "red", "ulpfec", "flexfec-03"})


# Collector 1.19.0. Preserve missing cells (including timeouts) so the engine can still
# use the older per-codec answer. A partially completed grid need not have every profile.
GRID_SIZES = (
    "1280x720x30",
    "1920x1080x60",
    "2560x1440x60",
    "3840x2160x30",
    "3840x2160x60",
    "3840x2160x120",
    "7680x4320x30",
    "7680x4320x60",
)
GRID_PROFILES = ("h264", "h264_10", "hevc", "hevc_10", "hevc_422", "vp8", "vp9", "vp9_2", "av1", "av1_10", "av1_high")


def media_grid(value: Any, profiles: Collection[str] = GRID_PROFILES) -> dict[str, str]:
    """The capture's capabilities.media_grid as patch 0140 (and WebKit's 0123) takes it: {"decode/hevc": a character per
    GRID_SIZES}, x where it was not measured. {} for a capture without one."""
    if not isinstance(value, dict) or not isinstance(sizes := value.get("sizes"), list):
        return {}
    if len(sizes) > 64 or not all(isinstance(s, str) for s in sizes) or len(set(sizes)) != len(sizes):
        return {}
    grid = {}
    for query in ("decode", "encode_record", "encode_webrtc", "hw_decode", "hw_encode"):
        if not isinstance(rows := value.get(query), dict):
            continue
        hardware = query.startswith("hw_")
        codes = {"0": "0", "1": "1"} if hardware else {"-": "-", "s": "s", "sS": "S", "se": "e", "sSe": "E"}
        for profile in profiles:
            row = rows.get(profile)
            if not isinstance(row, str) or len(row) > 256:
                continue
            cells = list(row) if hardware else row.split()
            if len(cells) != len(sizes):
                continue
            answers = dict(zip(sizes, cells, strict=True))
            packed = "".join(codes.get(answers.get(size, ""), "x") for size in GRID_SIZES)
            if packed.strip("x"):
                grid[f"{query}/{profile}"] = packed
    return grid


def hardware_video(value: Any) -> list[str] | None:
    """The H.264 configurations of the device's hardware encoder in the capture's capabilities.video_encoder, Baseline
    and High (patch 0194). None for a device without one."""
    rows = (
        [value.get(f"{codec} prefer-hardware") for codec in ("avc1.42001f", "avc1.640028")]
        if isinstance(value, dict)
        else []
    )
    found = [row.get("description") for row in rows if isinstance(row, dict)]
    records = [r for r in found if isinstance(r, str) and re.fullmatch(r"(?:[0-9a-f]{2}){16,256}", r)]
    return records if len(records) == 2 else None


def webrtc_video_codecs(seen: Any) -> dict[str, list[list[str]]] | None:
    """The capture's capabilities.webrtc_codecs as --lds-webrtc-codecs takes them (patch 0087): the video codecs each
    way as [name, fmtp], without the engine's own RTX, RED and FEC; None for a capture without them."""
    if not isinstance(seen, dict):
        return None
    out: dict[str, list[list[str]]] = {}
    for way, key in (("send", "sender.video"), ("receive", "receiver.video")):
        codecs = (seen.get(key) or {}).get("codecs") if isinstance(seen.get(key), dict) else None
        if not isinstance(codecs, list):
            return None
        out[way] = [[c["mime_type"].split("/", 1)[1], c.get("sdp_fmtp_line") or ""] for c in codecs
                    if isinstance(c, dict) and isinstance(c.get("mime_type"), str) and "/" in c["mime_type"]
                    and c["mime_type"].split("/", 1)[1].lower() not in WEBRTC_ENGINE_CODECS][:64]  # fmt: skip
    return out


def predicted_media_caps(
    codecs: Any, caps: dict[str, Any], deny: set[str], built: frozenset[str] = BUILD_CODECS
) -> dict[str, Any]:
    """media_caps_view of a session with these media_caps (MediaCap dicts by codec) and denied codecs."""
    off = {"supported": False, "smooth": False, "power_efficient": False, "hardware": False}
    out: dict[str, Any] = {}
    for c in codecs:
        if c in caps:
            out[c] = {"supported": True, **{k: bool(caps[c][k]) for k in ("smooth", "power_efficient", "hardware")}}
        elif c in built and c not in deny:  # this build's software decoder: smooth, not power efficient
            out[c] = {"supported": True, "smooth": True, "power_efficient": False, "hardware": False}
        else:
            out[c] = off
    return out


# The capture's known-answer probes: whether the device's browser noised canvas and audio readouts.
BROWSER_NOISE: dict[str, tuple[Adapter, str]] = {
    "render.canvas_noise": ("browser", "canvas"),
    "audio.noise": ("audio", "audio"),
}
# What the profile's static noise changes: canvas exports and offline audio; not the masked render (what the
# noise leaves of it) nor render.canvas_cpu's getImageData readback, which noise_over_class() compares instead.
PROFILE_NOISED = tuple(p for s in ("canvas", "audio") for p in noise.SURFACES[s] if p != "audio.offline_render_masked")
# A compared row LDS applies a mechanism to (an engine-output probe of the device class): the env key whose mechanism
# makes the session's value the device's, for a device on Chromium (Blink) only.
APPLIED_BY = {
    "render.canvas_cpu": "raster_arch",
    "cpu.libm_trig": "libm",
    "render.canvas_text": "font_platform",
    "render.text_metrics": "font_platform",
    "render.text_scripts": "font_platform",
    "render.emoji_metrics": "font_platform",  # a Mac's only: CoreText's Apple Color Emoji advance and box (_applied_by)
    "render.dom_rects": "font_platform",  # the text's line boxes: the OS's ascent rules (0033) and Han cascade (0099)
    "fonts.coverage": "fonts",
    "audio.offline_render_hash": "audio_arch",
    "audio.compressor_sum": "audio_arch",
    "audio.offline_render_masked": "audio_arch",
    "cpu.nan_sign": "default_nan",
}
PROFILE_NOISE = "profile noise on: canvas exports and offline audio carry this profile's static noise; not compared"
NOISE_OVER_CLASS = (
    "; profile noise on: the exports carry this profile's static noise over the device class's raster, so the "
    "getImageData readback, which the noise leaves exact, is compared"
)
ADAPTER_CATEGORY: dict[Adapter, str] = {
    "browser": "browser",
    "display": "display",
    "webgl": "gpu",
    "audio": "audio",
    "fonts": "fonts",
}


def _family(doc: DeviceSnapshotDoc) -> Any:
    """The captured browser family; Samsung Internet where collectors 1.11.0 and older read Google Chrome's
    Chromium: Samsung Internet 30 names its Client Hints brand "Samsung Browser", its UA keeps SamsungBrowser/."""
    fam = doc.value("browser", "family")
    ua = doc.value("platform", "user_agent")
    return "samsung" if fam == "chrome" and isinstance(ua, str) and "SamsungBrowser/" in ua else fam


def _no_trust_anchor_ids(doc: DeviceSnapshotDoc) -> str:
    """What in a capture names a browser whose ClientHello has no Trust Anchor IDs (emulation.NO_TRUST_ANCHOR_IDS),
    else "": its brand list, its family, or, for a Brave capture of collector 1.0.0 (no brand list; its UA and family
    are Chrome's), the WebGL vendor Brave farbles to "Brave" or the device's user-declared description."""
    ua = doc.value("platform", "ua_data")
    listed = ua.get("brands") if isinstance(ua, dict) else None
    brands = {name for b in listed or [] if isinstance(b, dict) and isinstance(name := b.get("brand"), str)}
    if named := brands & emulation.NO_TRUST_ANCHOR_IDS:
        return f"the device's brand list names {min(named)}"
    if (family := _family(doc)) in ("brave", "samsung"):
        return f"the device's browser family is {family}"
    names = "|".join(map(re.escape, sorted(emulation.NO_TRUST_ANCHOR_IDS)))
    for what, text in (("WebGL vendor", doc.value("gpu", "webgl.unmasked_vendor")),
                       ("user-declared description", doc.device.description)):  # fmt: skip
        if isinstance(text, str) and (m := re.search(rf"\b({names})\b", text)):
            return f"the device's {what} names {m[1]}"
    return ""


OWN_BRANDS = {"samsung": r"^Samsung (Internet|Browser)$", "edge": r"^Microsoft Edge$", "opera": r"^Opera$"}


def _own_client_hints(doc: DeviceSnapshotDoc, family: Any) -> ClientHints | None:
    """A Chromium-based browser's captured Client Hints, where its brand list names that browser."""
    ua = doc.value("platform", "ua_data")
    high = ua.get("high_entropy") if isinstance(ua, dict) else None
    if not isinstance(high, dict) or not isinstance(family, str) or family not in OWN_BRANDS:
        return None
    try:
        brands = [Brand.model_validate(b) for b in ua.get("brands") or []]
        full = [Brand.model_validate(b) for b in high.get("fullVersionList") or []]
        if not any(re.match(OWN_BRANDS[family], b.brand) for b in brands) or len(full) != len(brands):
            return None
        return ClientHints(brands=brands, full_version_list=full, platform=str(ua.get("platform") or ""),
                           platform_version=str(high.get("platformVersion") or ""),
                           architecture=str(high.get("architecture") or ""), bitness=str(high.get("bitness") or ""),
                           model=str(high.get("model") or ""), mobile=bool(ua.get("mobile")),
                           wow64=bool(high.get("wow64")))  # fmt: skip
    except ValidationError:
        return None


# ---- per-dimension choices ------------------------------------------------------------------------
# The env key of a device-class row (APPLIED_BY) -> its part of environment.host_classes
CLASS_PART = {"raster_arch": "raster", "audio_arch": "audio", "libm": "libm", "default_nan": "nan"}
SURFACE_PART = {"canvas": "raster", "audio": "audio", "webgl": "webgl"}  # an output surface's host class
# An explicit CPU class: the class switches it sets (its raster code paths, WebAudio's, the default NaN; libm stays the
# platform's)
CLASS_ENV: dict[str, dict[str, str]] = {
    "arm64": {"raster_arch": "arm64", "audio_arch": "arm64", "default_nan": "arm"},
    "arm64-apple": {"raster_arch": "arm64", "audio_arch": "arm64-apple", "default_nan": "arm"},
    "x64-ml3": {"raster_arch": "x64-ml3", "audio_arch": "x64-avx", "default_nan": "x86"},
    "x64-ml4": {"raster_arch": "x64-ml4", "audio_arch": "x64-avx", "default_nan": "x86"},
}
HOST_CLASS = (
    "LDS applies nothing to it: the profile leaves {what} to this host (no class switch); the session's own value is "
    "compared with the device's"
)
HOST_DIMENSION = "this host's own {what} (profile setting: host), not the device's"
# This host's native text stack (font_render system), per host OS
SYSTEM_TEXT = {
    "macos": "CoreText",
    "windows": "DirectWrite",
    "linux": "the host's fontconfig and FreeType (Chromium's and WebKitGTK's own stack, no --lds-font-platform)",
}
MIC_REASON = {
    "file": "LDS's virtual microphone under the device's names, playing the base profile's microphone source (silence "
    "without one)",
    "live": "LDS's virtual microphone under the device's names, fed while the session runs from the base profile's "
    "source (WebKit 0063's ring, a WAV source too; Chromium's virtual microphone plays its source live)",
    "none": "no LDS microphone: a Chromium session keeps the base profile's own media settings, a WebKit session "
    "lists none of the device's microphones",
}
PLATFORM_HINT = "take it from a saved device of the profile's own platform"
NO_GPU_STRINGS_HINT = (
    "GPU strings: take them from a saved device of the profile's platform that has them (Sources: gpu), or capture "
    "the device again"
)
HOST_HINT = "choose the device's (or a saved device's) values, or run the profile on a host of its platform"


def surface_modes(cfg: ConfigurationSettings) -> dict[str, str]:
    """Each output surface's mode: its own choice, else the profile's noise mode's (profile: noise, device: config)."""
    base = "noise" if cfg.noise == "profile" else "config"
    return {s: getattr(cfg.surfaces, s) or base for s in SURFACES}


def noised_surfaces(cfg: ConfigurationSettings) -> list[str]:
    return [s for s, mode in surface_modes(cfg).items() if mode == "noise"]


OS_BUCKETS = ("macos", "android", "ios", "windows")  # gpu_buckets.json's own buckets of an OS


def host_choices(cfg: ConfigurationSettings) -> list[tuple[str, str]]:
    """(settings path, what) of each choice that takes this host's own values: offered only where the host runs the
    profile's platform, else they would bring another platform's values into the profile. Masked
    GPU strings are not among them: a bucket of the profile's OS, refused only where it has none here
    (_Builder._gpu_identity)."""
    out = [
        (path, what)
        for path, what, on in (
            ("display.source", "screen and window", cfg.display.source == "host"),
            ("webgl.identity", "GPU strings", cfg.webgl.identity == "host"),
            ("cpu.cpu_class", "CPU class", cfg.cpu.cpu_class == "host"),
            ("fonts.source", "font set", cfg.fonts.source == "host"),
            ("fonts.rendering", "text rendering", cfg.fonts.rendering == "system"),
            ("audio.source", "audio output format", cfg.audio.source == "host"),
        )
        if on
    ]
    modes = surface_modes(cfg)
    out += [(f"surfaces.{s}", f"{s} output") for s in SURFACES if modes[s] == "host"]
    return [(f"configuration_settings.{path}", what) for path, what in out]


def mac_stock_families(pdoc: DeviceSnapshotDoc | None) -> list[str]:
    """The stock families a macOS device of its version has that no capture's probe names (MAC_STOCK_SINCE). Safari's
    user agent says 10.15.7 on every macOS (older captures: no version): a Safari of MAC_STOCK_SINCE or newer, whose
    macOS is not known (Safari 27.2 runs on 26 and 27), gets the families both have, not those of one of them
    (MAC_STOCK_UNTIL): Safari 27.2's engine on macOS 27.2 draws "Al Bayan" by name, PostScript name and
    local()."""
    if pdoc is None or os_name(pdoc) != "macos":
        return []
    major = str(pdoc.value("platform", "os_version") or "").split(".")[0]
    safari = str(pdoc.value("browser", "version") or "").split(".")[0]
    frozen = major in ("", "10") and pdoc.value("browser", "family") == "safari"
    if frozen and safari.isdigit() and int(safari) >= MAC_STOCK_SINCE:
        return list(emulation.coretext_names()["unprobed"])
    if not major.isdigit() or int(major) < MAC_STOCK_SINCE:
        return []
    until = [f for f, last in MAC_STOCK_UNTIL.items() if int(major) <= last]
    return [*emulation.coretext_names()["unprobed"], *until]


def android_desktop(doc: DeviceSnapshotDoc) -> bool:
    """Chrome's desktop site override sends Linux x86-64 in the UA and Client Hints. Blink keeps Android's
    navigator.platform. Require the same snapshot's measured touch and ARM NaN before inferring its CPU."""
    if os_name(doc) != "linux" or doc.value("browser", "engine") != "blink":
        return False

    def captured(category: str, name: str) -> Any:
        obs = doc.obs(category, name)
        return obs.value if obs and obs.status == "available" else None

    return (
        captured("platform", "navigator_platform") == "Linux armv81"
        and captured("platform", "architecture") == "x86"
        and captured("platform", "mobile") is False
        and "X11; Linux x86_64" in (captured("platform", "user_agent") or "")
        and (captured("browser", "max_touch_points") or 0) > 0
        and captured("cpu", "nan_sign") == 127
    )


def doc_arch(doc: DeviceSnapshotDoc) -> str:
    """The snapshot's CPU architecture, accounting for Android's desktop site override."""
    arm = chrome_ranges.arm_cpu(os_name(doc), doc.value("platform", "architecture"))
    return "arm" if arm or android_desktop(doc) else "x86"


# what a GPU's strings say about the CPU it comes with (Apple GPUs only in Apple silicon; Adreno, Mali,
# PowerVR, Xclipse and Immortalis only in ARM SoCs; Intel, AMD and NVIDIA in a Mac only with an Intel CPU). WebKit's
# "Apple GPU" and "apple" adapter are what Safari reports for every Mac GPU, Intel's too: no family.
GPU_FAMILIES = (
    ("apple", r"ANGLE \(Apple|Apple M\d"),
    ("arm", r"Adreno|Mali|Immortalis|PowerVR|Xclipse|Qualcomm|\bARM\b|valhall"),
    ("pc", r"Intel|NVIDIA|GeForce|Quadro|\bAMD\b|Radeon"),
)


def gpu_family(doc: DeviceSnapshotDoc) -> str | None:
    """apple, arm (an ARM SoC's GPU) or pc (Intel, AMD, NVIDIA) by a snapshot's unmasked renderer and WebGPU adapter
    vendor; None unknown."""
    adapter = doc.value("gpu", "webgpu.adapter")
    vendor = adapter.get("vendor") if isinstance(adapter, dict) else None
    text = f"{doc.value('gpu', 'webgl.unmasked_renderer') or ''} {vendor if vendor != 'apple' else ''}"
    return next((family for family, rx in GPU_FAMILIES if re.search(rx, text, re.I)), None)


def gpu_cpu_mismatch(docs: dict[str, DeviceSnapshotDoc], cpu_class: str, platform: str | None) -> str:
    """A GPU and CPU pair no real device has: the pair of the gpu category's GPU and a CPU
    architecture of the profile no device has, named; "" when they fit or are unknown. Both architectures are judged:
    the CPU's (its class, or the cpu category's device; a host class is this host's own) and the one pages read, the
    platform category's (UA-CH architecture; Chrome reports arm also for an x64 build on an ARM Mac or PC)."""
    gdoc = docs.get("gpu")
    family = gpu_family(gdoc) if gdoc else None
    if family is None:
        return ""
    archs: list[tuple[str, str]] = []
    if cpu_class in CLASS_ENV:
        archs.append(("arm" if cpu_class.startswith("arm64") else "x86", "CPU"))
    elif cpu_class != "host" and (cdoc := docs.get("cpu")):
        archs.append((doc_arch(cdoc), "CPU"))
    if pdoc := docs.get("platform"):
        archs.append((doc_arch(pdoc), "CPU (the platform's UA-CH architecture)"))
    gpu_name = gdoc.value("gpu", "webgl.unmasked_renderer") if gdoc else None
    for arch, what in archs:
        pair = f"GPU {gpu_name or family!r} with an {'x86' if arch == 'x86' else 'ARM'} {what}"
        if family == "apple" and arch == "x86":
            return f"{pair}: Apple GPUs come only with Apple silicon (arm64)"
        if family == "arm" and arch == "x86":
            return f"{pair}: an ARM SoC's GPU (Adreno, Mali, PowerVR, Xclipse) comes only with its ARM CPU"
        if family == "pc" and arch == "arm" and platform == "macos":
            return f"{pair}: a Mac with an Intel, AMD or NVIDIA GPU has an Intel CPU (x86)"
    return ""


def recommendations(platform: str | None, arch: str | None, host: HostInfo) -> list[dict[str, str]]:
    """Choices this host suits the profile's platform with (the editor shows them, the API returns them): a host of the
    platform its own fonts, text stack, GPU (with the device's strings) and, of the device's architecture, CPU; any
    other host the device's class and LDS's portable stack. An x86 identity on an ARM host is warned about."""
    from lds.runtime.browser import emulation

    out: list[dict[str, str]] = []

    def add(setting: str, value: str, reason: str, level: str = "recommended") -> None:
        out.append({"setting": setting, "value": value, "reason": reason, "level": level})

    host_arch = "arm" if emulation.ARM_HOST else "x86"
    if platform is not None and platform == host.host_os:
        add("fonts.source", "host", f"this {platform} host's own fonts are a {platform} device's")
        add("fonts.rendering", "system", f"this host's native text stack ({SYSTEM_TEXT[platform]}) is the platform's")
        if gpu.webgl_backend("auto", host.webgl_host) == "gpu":  # this build showed hardware WebGL here (or unknown)
            add("webgl.backend", "gpu", "this host's GPU renders WebGL")
        add("webgl.identity", "device", "pages read the device's GPU strings, not this host's")
        if arch == host_arch:
            add("cpu.cpu_class", "host", f"this host's CPU has the device's architecture ({arch}): its code paths")
        else:
            add("cpu.cpu_class", "device", f"the device is {arch}, this host {host_arch}: the device's class")
    else:
        where = f"a {host.host_os} host" if platform else "this host"
        add("cpu.cpu_class", "device", f"the device's class: {where} does not run the profile's platform")
        add("fonts.rendering", "portable", "LDS's text stack, the same on every host")
        add("fonts.source", "device", "the device's (or the platform preset's) fonts in a closed set")
    if arch == "x86" and host_arch == "arm":
        add("cpu.cpu_class", "device", "x86_identity_on_arm_host: an x86 identity on this ARM host shows ARM's NaN and "
            "code paths; run it on a Linux or Windows x86-64 host", "warning")  # fmt: skip
    return out


@dataclass
class HostInfo:
    host_os: str
    build: dict[str, Any] | None  # {id, version, major, features}
    pulseaudio: bool
    font_families: set[str]
    webgl_host: dict[str, Any] | None = None  # observed host WebGL {"webgl.extensions": [...], ...} or None
    name: str = field(default_factory=socket.gethostname)
    webkit: bool = False  # the WebKitGTK backend runs here (lds.runtime.webkit.available: the LDS-patched library)
    webkit_reason: str = ""  # why it does not (lds.runtime.webkit.status), e.g. a stock WebKitGTK
    webkit_features: frozenset[str] = frozenset()  # build features, optional patches (lds.runtime.webkit.features)
    cpu_quota: bool = False  # LDS may cap a WebKit run with a cgroup cpu.max quota (lds.platform.linux.cgroup.status)
    cpu_quota_reason: str = ""  # why it may not, e.g. "lds.service needs Delegate=yes: ..."
    tls: bool = False  # the LDS TLS proxy's engine (curl_cffi, the 'tls' extra) is installed: lds.devicelab.tls
    tls_reason: str = ""  # why it is not
    # per Android release: its fonts.xml over this host's files (lds.runtime.browser.android_fonts.resolve)
    android_fonts: dict[int, Any] = field(default_factory=dict)
    # a session takes the profile's font set (a closed fontconfig) on Linux, and elsewhere: Chromium with win-0033 or
    # mac-0033 (feature font_platform), WebKit with the Windows prefix's fontconfig (win/0021)
    chromium_fontconfig: bool = False
    webkit_fontconfig: bool = False
    font_hashes: dict[str, str] = field(default_factory=dict)  # SHA-256 -> name of each font library file
    # the installed families drawing each script of the capture's coverage probe (FontLibrary.script_fonts)
    script_fonts: dict[str, list[str]] = field(default_factory=dict)
    # the same of the font library alone: a device of another OS than this host's takes its fonts from there only
    library_families: set[str] = field(default_factory=set)
    library_scripts: dict[str, list[str]] = field(default_factory=dict)
    # per library platform (fonts.PLATFORMS) while a library file has one: the four font fields above without the
    # files of another OS (fonts.foreign_files), as a session of that OS's identity loads them (for_platform)
    platform_fonts: dict[str, dict[str, Any]] = field(default_factory=dict)

    def for_platform(self, os_name: str | None) -> HostInfo:
        """This host as an identity of `os_name` sees it: no font library file of another OS."""
        found = self.platform_fonts.get(identity_platform(os_name) or "")
        return dataclasses.replace(self, **found) if found else self

    @property
    def features(self) -> set[str]:
        return set((self.build or {}).get("features", []))

    @property
    def audio_output(self) -> bool:
        """The profile's audio output format applies: Chromium patch 0068 in the engine (every OS; WebKit's 0025 needs
        no server), else the profile's PulseAudio server (Linux)."""
        return "audio_live" in self.features or (self.host_os == "linux" and self.pulseaudio)

    @property
    def key(self) -> str:
        """Identifies the machine and build a calibration was measured on (Calibration.host)."""
        return f"{self.name}/{(self.build or {}).get('version', 'none')}"

    def summary(self) -> dict[str, Any]:
        return {
            "host_os": self.host_os,
            "build": {k: v for k, v in self.build.items() if k != "blink_features"} if self.build else None,
            "pulseaudio": self.pulseaudio,
            "font_families": len(self.font_families),
            # Device Lab's own verification without restrictions, not the registration probe's "gpu.*" keys
            "webgl_host": "webgl.extensions" in (self.webgl_host or {}),
            "webkit": self.webkit,
            "webkit_features": sorted(self.webkit_features),
            "cpu_quota": self.cpu_quota,
            "tls": self.tls,
            "key": self.key,
        }


@dataclass
class Resolved:
    env: BrowserEnvironmentConfig | None
    rows: list[ExpectedRow]
    issues: list[Issue]
    composite: bool
    sources: dict[str, str]  # category -> snapshot id
    fonts_method: str | None = None  # how the device enumerated fonts ("probe"/"local_font_access"); verify mirrors it
    platform: str | None = None  # the profile's platform (the source snapshot's OS): every source must be of it
    host_choices: bool = False  # this host runs that platform: its own values may be chosen (host_choices)
    recommendations: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "env": self.env.model_dump(mode="json", exclude_none=True) if self.env else None,
            "rows": [r.model_dump(mode="json") for r in self.rows],
            "issues": [i.model_dump(mode="json") for i in self.issues],
            "composite": self.composite,
            "sources": self.sources,
            "fonts_method": self.fonts_method,
            "platform": self.platform,
            "host_choices": self.host_choices,
            "recommendations": self.recommendations,
        }


def font_key(name: str) -> str:
    return "".join(name.split()).casefold()  # fontconfig compares family names ignoring case and blanks


def env_error(name: str, value: Any) -> str | None:
    """Why BrowserEnvironmentConfig refuses `name=value` (its own validators decide), or None."""
    try:
        BrowserEnvironmentConfig.model_validate({name: value})
    except ValidationError as e:
        return str(e.errors(include_url=False)[0]["msg"])
    return None


merge_limits = gpu.merge_limits


# Extensions SwiftShader lacks even with patch 0025's modes, and why
SOFTWARE_LACKS = {
    "WEBGL_compressed_texture_pvrtc": "PVRTC: neither SwiftShader nor ANGLE's Vulkan backend decodes it (an LDS build "
    "with patch 0081, feature angle_pvrtc, decodes it for an Apple GPU identity)"
}
FOREIGN = (
    "not a WebGL extension of this Chromium (Blink has no such name): another engine's (WebKit's WEBKIT_ prefixes) "
    "or a name the device's browser made up (Brave's farbling adds an invented one per session), which LDS does not "
    "reproduce"
)
GAINED = {
    "swiftshader_ext": "dual-source blending, 16-bit UNORM texel buffers, SNORM and RGB9E5 colour attachments and the "
    "provoking-vertex convention in SwiftShader (patch 0025, --lds-swiftshader=ext)",
    "swiftshader_parallel": "ANGLE's parallel compile (stock --enable-angle-features=enableParallelCompileAndLink)",
}

# WebGPU (patch 0028). What SwiftShader's adapter cannot show of a device's features, and why.
WEBGPU_SOFTWARE_LACKS = {
    "shader-f16": "stock SwiftShader has no 16-bit float arithmetic (Vulkan shaderFloat16), which Dawn needs for "
    "shader-f16",
    "primitive-index": "stock SwiftShader has no geometry shaders, through which Dawn's Vulkan backend gives "
    "primitive_index",
    "atomic-vec2u-min-max": "stock SwiftShader lacks 64-bit atomic min and max on storage buffers",
}
# The patch of each WebGPU feature SwiftShader's ext mode adds with a build feature (gpu.EXT_WEBGPU_BUILD); the rest of
# that mode's are patch 0025's
EXT_WEBGPU_PATCH = {"shader-f16": "0054", "primitive-index": "0055", "atomic-vec2u-min-max": "0184"}
F16_ROUNDED = (
    "shader-f16 computes each binary16 result in fp32 and rounds it to the nearest binary16 (exact for +, -, *, / and "
    "sqrt, one rounding for built-ins and dot products)"
)
WEBGPU_FOREIGN = (
    "not a WebGPU feature of this Chromium (Blink's GPUFeatureName has no such name): another engine's (Safari's "
    "float16-renderable, float32-renderable), which LDS does not reproduce"
)
# The best value of each limit Chromium reports anywhere: the top of Dawn's tiers (Limits.cpp; Chromium keeps
# tiered_adapter_limits on), so a capture above it is another engine's (Safari reports its Metal limits untiered).
WEBGPU_CHROME_TOP = {
    "maxComputeWorkgroupStorageSize": 65536, "maxComputeInvocationsPerWorkgroup": 1024,
    "maxComputeWorkgroupSizeX": 1024, "maxComputeWorkgroupSizeY": 1024, "maxComputeWorkgroupSizeZ": 64,
    "maxComputeWorkgroupsPerDimension": 65535, "maxStorageBufferBindingSize": 4294967292,
    "maxBufferSize": 4294967292, "maxDynamicUniformBuffersPerPipelineLayout": 10,
    "maxDynamicStorageBuffersPerPipelineLayout": 8, "maxSampledTexturesPerShaderStage": 48,
    "maxSamplersPerShaderStage": 16, "maxStorageTexturesPerShaderStage": 8, "maxStorageTexturesInFragmentStage": 8,
    "maxStorageTexturesInVertexStage": 8, "maxUniformBuffersPerShaderStage": 12, "maxStorageBuffersPerShaderStage": 16,
    "maxStorageBuffersInFragmentStage": 16, "maxStorageBuffersInVertexStage": 16,
    "maxColorAttachmentBytesPerSample": 128, "maxInterStageShaderVariables": 28, "maxTextureDimension1D": 16384,
    "maxTextureDimension2D": 16384, "maxTextureDimension3D": 2048, "maxTextureArrayLayers": 2048,
    "maxImmediateSize": 64, "maxBindGroups": 4, "maxBindGroupsPlusVertexBuffers": 24, "maxBindingsPerBindGroup": 1000,
    "maxUniformBufferBindingSize": 65536, "minUniformBufferOffsetAlignment": 256,
    "minStorageBufferOffsetAlignment": 256, "maxVertexBuffers": 8, "maxVertexAttributes": 30,
    "maxVertexBufferArrayStride": 2048, "maxColorAttachments": 8,
}  # fmt: skip
# Before 0183 the WebGPU validation ceiling followed the allocation ceiling.
WEBGPU_ABOVE_SOFTWARE = {
    name: "this build limits WebGPU to SwiftShader's 1 GiB allocation size (needs swiftshader_buffers and limits mode)"
    for name in ("maxBufferSize", "maxStorageBufferBindingSize")
}
NO_WEBGPU_CAPS = "this Chromium build lacks LDS patch 0028 (feature webgpu_caps)"
# A WebKit session's WebGPU: the LDS WebKitGTK's build feature webgpu (WebCore's WebGPU on Dawn, patches
# 0067-0069) and patch 0068's LDS_WEBGPU_* (feature webgpu_caps), which take Chromium patch 0028's rules. There is no
# table of what its software adapter shows: the device's lists are planned, the session report names what it lacks.
WEBKIT_WEBGPU = (
    "navigator.gpu of the LDS WebKitGTK (build feature webgpu, native/webkit 0067-0069: WebCore's WebGPU on Dawn), on "
    "only for a device whose capture had an adapter: Dawn's Vulkan CPU adapter on the prefix's SwiftShader "
    "(build.sh: the LDS Chromium series' SwiftShader, its raised limits and features, an Apple GPU's math; a "
    "prefix built before it: this host's lavapipe), the same on every host, VK_DRIVER_FILES naming it alone (no GPU "
    "driver of this host is loaded); compute and rendering run in software, so its pixels are SwiftShader's, not "
    "the device GPU's"
)
WEBKIT_ADAPTER_LACKS = (
    "Dawn's Vulkan CPU adapter (the prefix's SwiftShader, its raised limits and features; lavapipe on a prefix "
    "built before it) lacks them; LDS cannot add a capability"
)
NO_WEBKIT_WEBGPU_CAPS = "the WebKitGTK this host loads lacks LDS WebKit patch 0068 (feature webgpu_caps)"
# What the engine_not_reproducible warning says of the host's WebKit port, by HostInfo.host_os: GTK's (fontconfig,
# glibc's locales, its own audio server, network namespaces) or the Cocoa port's (native/webkit/mac: the families by
# name, mac 0012; mac 0014's output; no network namespace), on both the LDS WebKit from the WebKitGTK release's source
WEBKIT_PORT_TEXT = {
    "port": ("WebKitGTK (the Linux port of WebKit, not Apple WebKit)",
             "the LDS WebKit for macOS (WebKit's Cocoa port, built from the WebKitGTK release's source with LDS's "
             "patches; not Safari's own build)"),
    "own": ("WebKitGTK's", "the Cocoa port's (CFNetwork's)"),
    "library": ("LDS-patched WebKitGTK (native/webkit)", "LDS-patched WebKit for macOS (native/webkit/mac)"),
    "fonts": ("a closed fontconfig", "only the set's families by name, mac 0012"),
    "audio": ("its own audio server", "mac 0014's output at the device's rate"),
    "locale": (" (the locale for glibc only when it is installed on this host, locale -a)", ""),
    "tls": ("with OS isolation on WireGuard/OpenVPN inside a network namespace of the session; none with OS isolation "
            "otherwise, or when the installed curl_cffi lacks that model", "none when the installed curl_cffi lacks "
            "that model"),
    "quota": ("cgroup cpu.max", "SIGSTOP/SIGCONT duty cycle"),  # lds.platform.cpu_quota.MECHANISM of each
    "webgpu": ("WebKitGTK has no WebGPU backend", "this LDS WebKit for macOS prefix has no Dawn: mac 0021"),
}  # fmt: skip


def webkit_port_text(host_os: str) -> dict[str, str]:
    """WEBKIT_PORT_TEXT for a host: the Cocoa port's on macOS, else GTK's."""
    return {k: v[host_os == "macos"] for k, v in WEBKIT_PORT_TEXT.items()}


# a prefix without the build feature webgpu; the Cocoa port's own WebGPU (WebGPU.framework) is this Mac's GPU's
NO_DAWN = (
    "the LDS WebKit for macOS prefix has no Dawn (build feature webgpu, native/webkit/mac 0021): the Cocoa port's own "
    "WebGPU would show this Mac's GPU, so no WebGPU adapter is offered"
    if sys.platform == "darwin"
    else "WebKitGTK offers no WebGPU adapter on this host (WebGPU through Dawn needs the build feature webgpu)"
)
WEBKIT_WEBGPU_ALT = "build the LDS WebKitGTK prefix with patch 0068 (native/webkit/build.sh)"
# LDS_WEBGPU_LIMITS takes WebGPU's 31 standard limits; WebKit's storage limits of one stage follow the per-stage one
WEBKIT_WEBGPU_FOLLOW = {f"maxStorage{k}In{s}Stage": f"maxStorage{k}PerShaderStage"
                        for k in ("Buffers", "Textures") for s in ("Vertex", "Fragment")}  # fmt: skip
WEBKIT_SUBGROUPS = (
    "this prefix lacks swiftshader_subgroups, so GPUAdapterInfo retains the software adapter's subgroup sizes"
)
SUBGROUPS_SOFTWARE = "this build lacks swiftshader_subgroups, so SwiftShader runs 4-lane subgroups"


def webgpu_missing_why(missing: list[str], where: str, features: set[str]) -> str:
    """Why the device's WebGPU features this adapter lacks stay unavailable."""
    gained = set(gpu.table()["swiftshader_webgpu_ext"]["webgpu.features"])
    parts = []
    for name in missing:
        if where != "software":
            parts.append(f"{name}: this host's WebGPU adapter lacks it")
        elif name in WEBGPU_SOFTWARE_LACKS:
            build = gpu.EXT_WEBGPU_BUILD.get(name)
            adds = f" (an LDS build with patch {EXT_WEBGPU_PATCH[name]}, feature {build}, adds it)" if build else ""
            parts.append(f"{name}: {WEBGPU_SOFTWARE_LACKS[name]}{adds}")
        elif name in gained and "swiftshader_ext" not in features:
            parts.append(f"{name}: an LDS build with patch 0025 (feature swiftshader_ext) shows it on SwiftShader")
        else:
            parts.append(f"{name}: SwiftShader's adapter lacks it")
    return "; ".join(parts)


def gained_why(allowed: list[str]) -> str:
    """The plan's words for the allowed extensions SwiftShader shows only in a mode the launch turns on for them."""
    t = gpu.table()
    out = ""
    for mode, how in GAINED.items():
        names = sorted({x for ctx in ("webgl", "webgl2") for x in allowed if x in t[mode][f"{ctx}.extensions"]})
        out += f"; {', '.join(names)}: {how}" if names else ""
    return out


def missing_why(missing: list[str], software: bool, features: set[str]) -> str:
    """Why the device's extensions this renderer lacks stay unavailable: another engine's or browser's names, what
    SwiftShader cannot do, what a build without patch 0025 lacks, or a host GPU's own set."""
    known = set(gpu.table()["blink_extensions"])
    gained = {x for ctx in ("webgl", "webgl2") for x in gpu.table()["swiftshader_ext"][f"{ctx}.extensions"]}
    foreign = [x for x in missing if x not in known]
    lacks = [x for x in missing if x in known and software and x in SOFTWARE_LACKS]
    rest = [x for x in missing if x in known and x not in lacks]
    parts = [f"{', '.join(foreign)}: {FOREIGN}"] if foreign else []
    parts += [SOFTWARE_LACKS[x] for x in lacks]
    if rest:
        why = f"{', '.join(rest)}: this renderer lacks them"
        if software and set(rest) & gained and "swiftshader_ext" not in features:
            why += "; an LDS build with patch 0025 (feature swiftshader_ext) shows them on SwiftShader"
        elif not software and set(rest) <= {x for k, v in gpu.swiftshader_caps(features).items()
                                             if k.endswith(".extensions") for x in v}:  # fmt: skip
            why += "; SwiftShader shows them (WebGL backend swiftshader)"
        parts.append(why)
    return "; ".join(parts)


def shortfall(device: dict[str, Any], seen: dict[str, Any] | None, one: bool = False) -> list[str]:
    """What of a device's captured WebGL values (snapshot keys "webgl.limits", "webgl2.extensions", ...) a renderer
    that showed `seen` cannot show by lowering: limits above its own, extensions and sample counts it lacks, a
    precision above its own. Empty when it can show everything. `one`: the build lists a device's
    count 1 where a format multisamples (patch 0020, webgl_caps_samples_one)."""
    if not seen:
        return []
    out: list[str] = []
    dev = merge_limits(device.get("webgl.limits"), device.get("webgl2.limits"))
    own = merge_limits(seen.get("webgl.limits"), seen.get("webgl2.limits"))
    for name, v in sorted(dev.items()):
        h = own.get(name)
        low = name == "MIN_PROGRAM_TEXEL_OFFSET"
        known = name in WEBGL_LIMITS and name not in REPORTED_LIMITS
        if known and isinstance(v, int) and isinstance(h, int) and ((v < h) if low else (v > h)):
            out.append(f"{name} {v} ({h} here)")
    for ctx in ("webgl", "webgl2"):
        d, h = device.get(f"{ctx}.extensions"), seen.get(f"{ctx}.extensions")
        if isinstance(d, list) and isinstance(h, list):
            out += sorted({str(x) for x in d} - {str(x) for x in h})
    d, h = device.get("webgl2.samples"), seen.get("webgl2.samples")
    if isinstance(d, dict) and isinstance(h, dict):
        out += [
            f"{f} samples {c}"
            for f, c in sorted(d.items())
            if isinstance(c, list) and not set(c) <= {*h.get(f, []), *([1] if one and h.get(f) else [])}
        ]
    d, h = device.get("webgl.precision"), seen.get("webgl.precision")
    if isinstance(d, dict) and isinstance(h, dict):
        out += [f"{k} {v}" for k, v in sorted(d.items()) if isinstance(v, list) and isinstance(h.get(k), list)
                and any(a > b for a, b in zip(v, h[k], strict=False))]  # fmt: skip
    return list(dict.fromkeys(out))


def _few(items: list[str], n: int = 4) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


# Snapshot values the host GPU's row weighs (shortfall)
DEVICE_GL = (
    "webgl.limits",
    "webgl2.limits",
    "webgl.extensions",
    "webgl2.extensions",
    "webgl2.samples",
    "webgl.precision",
)


def placeholder_ua(ua: str) -> str:
    """Chrome's version becomes {major}/{full}, so the running build's own version is reported."""
    if re.search(r"Chrome/\d+\.0\.0\.0", ua):
        return re.sub(r"Chrome/\d+\.0\.0\.0", "Chrome/{major}.0.0.0", ua)
    return re.sub(r"Chrome/\d+(\.\d+){3}", "Chrome/{full}", ua)


class _Builder:
    def __init__(
        self,
        profile: LabProfileCreate,
        docs: dict[str, DeviceSnapshotDoc],
        host: HostInfo,
        webkit: bool = False,
        noised: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self.p, self.host, self.webkit_session = profile, host, webkit
        self.noised = noised or {}  # category -> the source snapshot's browser noise (lds.devicelab.noise)
        self.cfg = profile.configuration_settings
        self.docs = docs
        self.env: dict[str, Any] = {}
        self.rows: list[tuple[ExpectedRow, str]] = []  # (row, key of its mechanism status)
        self.issues = Issues()
        # the CPU class: host and per-surface host leave classes to this host, an explicit class
        # sets them; device takes the cpu category's snapshot's (its own canvas and audio rows when it is another's)
        self.cls = self.cfg.cpu.cpu_class
        modes = surface_modes(self.cfg)
        parts = {"raster", "audio", "libm", "nan"} if self.cls == "host" else set()
        self.host_classes = parts | {part for s, part in SURFACE_PART.items() if modes[s] == "host"}
        self.class_doc = "cpu" if "cpu" in self.cfg.sources and "cpu" in docs else None
        self.platform: str | None = None  # the profile's platform; resolve() sets it with foreign_host
        self.foreign_host = False  # this host runs another platform than the profile's: none of its own values
        self.missing_emoji_3d = False

    def cpu_class(self) -> None:
        """The CPU class's env, before the adapters' rows: the classes left to this host, an
        explicit class's switches, or the architecture of a saved device the cpu category comes from."""
        if self.host_classes:
            self.env["host_classes"] = sorted(self.host_classes)
        if self.cls in CLASS_ENV:
            self.env |= CLASS_ENV[self.cls]
        elif self.cls == "device" and (cdoc := self.docs.get("cpu")):
            if android_desktop(cdoc):  # the Linux Client Hints would select x86 and glibc at launch
                self.env |= CLASS_ENV["arm64"]
                self.env["libm"] = "bionic"
            elif self.class_doc and (pdoc := self.docs.get("platform")) and (arch := doc_arch(cdoc)) != doc_arch(pdoc):
                apple = os_name(cdoc) == "macos"
                self.env |= CLASS_ENV["x64-ml3" if arch == "x86" else "arm64-apple" if apple else "arm64"]
        if self.cls != "device":
            how = "this host's own" if self.cls == "host" else f"the {self.cls} class"
            self.row(
                "browser",
                "cpu.class",
                None,
                self.cls,
                plan="INFO",
                reason=f"canvas raster, WebAudio's code paths, libm and the default NaN: {how} (profile setting)",
            )

    def row(
        self,
        adapter: Adapter,
        parameter: str,
        source: Any,
        requested: Any = None,
        plan: Plan = "APPLY",
        key: str = "",
        reason: str = "",
        alternative: str = "",
    ) -> None:
        if plan == "APPLY" and requested != source and source is not None and not reason:
            reason = "overridden in the profile"
        if plan == "NOT_REQUESTED" and reason.startswith("not captured on the device"):
            reason = self._why_missing(parameter, reason)
        self.rows.append(
            (
                ExpectedRow(
                    adapter=adapter,
                    parameter=parameter,
                    source=_json(source),
                    requested=_json(requested),
                    plan=plan,
                    reason=reason,
                    alternative=alternative,
                ),
                key,
            )
        )

    def val(self, category: str, name: str) -> Any:
        doc = self.docs.get(category)
        return doc.value(category, name) if doc else None

    def _collector(self, category: str) -> tuple[int, ...]:
        """The version of the capture page that read a category; () for none."""
        doc = self.docs.get(category)
        return tuple(int(x) for x in re.findall(r"\d+", doc.collector_version)[:3]) if doc else ()

    def _why_missing(self, parameter: str, reason: str) -> str:
        """What the capture says about a value it lacks (category.name is the parameter's observation): a browser that
        does not expose it needs no new capture, an API that needs a permission says which."""
        category, _, name = parameter.partition(".")
        doc = self.docs.get(category)
        o = doc.obs(category, name) if doc else None
        if o is None or o.status in ("available", "user_declared"):
            return reason
        if o.status == "unsupported" or o.note == "not exposed by this browser":
            return "the device's browser does not expose it: nothing to capture"
        return f"not captured on the device: {o.note}" if o.note else reason

    def setenv(self, adapter: Adapter, parameter: str, key: str, source: Any, value: Any, reason: str = "") -> bool:
        """Apply env[key]=value when the env model accepts it, else an UNSUPPORTED row with its reason."""
        if value is None:
            self.row(adapter, parameter, source, plan="NOT_REQUESTED", reason="not captured on the device")
            return False
        err = env_error(key, value)
        if err:
            self.row(adapter, parameter, source, plan="UNSUPPORTED", reason=f"LDS cannot apply {value!r}: {err}")
            return False
        self.env[key] = value
        self.row(adapter, parameter, source, value, key=key, reason=reason)
        return True

    def _cpu_performance(self, hc: Any) -> None:
        """navigator.cpuPerformance: Chrome's CPU class, the profile pref cpu_performance_tier_override,
        for every renderer. The captured class, else the one Chrome gives the device's thread count; Blink only (a
        WebKit session has no such API, as Safari)."""
        if self.webkit_session or self.val("browser", "engine") != "blink":
            return
        perf = self.val("cpu", "performance")
        if isinstance(perf, int) and not isinstance(perf, bool) and perf > 0:
            self.setenv(
                "browser",
                "cpu.performance",
                "cpu_performance",
                perf,
                perf,
                reason="Chrome's own override of the class (the profile pref cpu_performance_tier_override)",
            )
        elif isinstance(hc, int) and hc > 0:
            osn = os_name(self.docs["platform"]) if "platform" in self.docs else None
            arm = chrome_ranges.arm_cpu(osn, self.val("platform", "architecture"))  # as the launch's (emulation)
            tier = chrome_ranges.cpu_performance_tier(hc, osn, arm)
            self.row("browser", "cpu.performance", None, tier, key="cpu_performance_class", reason=(
                f"not captured (collector 1.12.1): the class Chrome gives {hc} threads of a CPU model it does not "
                "know (the profile pref cpu_performance_tier_override)"))  # fmt: skip

    def _full_version(self, ch: dict[str, Any], high: dict[str, Any]) -> str:
        """ua_hints-1: the full version the lists carry (patch 0060, ch_full_version): the device's own when it ran
        this build's major, else the one most of the platform's stable Chrome runs (Google's version history, at
        launch: resolve_for_build). Sets ch["full_version"]; returns the row's reason."""
        build = self.host.build or {}
        major = build.get("major")
        if "ch_full_version" not in self.host.features or not major:
            return f"the full version is this build's ({build.get('version') or '?'}, no patch feature ch_full_version)"
        lists = high["fullVersionList"] if isinstance(high.get("fullVersionList"), list) else []
        names = ("Google Chrome", "Chromium")
        own = [b.get("version") for b in lists if isinstance(b, dict) and b.get("brand") in names]
        full = next((v for v in [*own, high.get("uaFullVersion")] if isinstance(v, str) and v), None)
        if full and re.fullmatch(rf"{major}\.\d+\.\d+\.\d+", full):
            ch["full_version"] = full
            return f"the full version is the device's ({full})"
        key = chrome_releases.platform_key(ch["platform"], ch["architecture"], ch["bitness"], str(self.val(
            "platform", "user_agent") or ""))  # fmt: skip
        served = chrome_releases.most_served(int(major), key) or build.get("version") or "?"
        ran = f"the device ran {full}" if full else "the capture has no full version"
        why = f"the full version is the one most of Chrome {major} on {key} runs ({served}, Google's version history)"
        return f"{why}: {ran}"

    def _form_factors(self, mobile: bool) -> None:
        """Sec-CH-UA-Form-Factors: Chrome 158 sends Mobile or Desktop by the mobile hint (user_agent_utils.cc
        GetFormFactorsClientHint), and XR besides on an Android XR device; patch 0001 sends the first only."""
        ff = self.val("platform", "form_factors")
        sent = ["Mobile" if mobile else "Desktop"]
        if not isinstance(ff, list):
            return
        if ff == sent:
            self.row("browser", "platform.form_factors", ff, sent, key="client_hints",
                     reason="from the mobile hint, as Chrome derives it (patch 0001)")  # fmt: skip
        else:
            self.row("browser", "platform.form_factors", ff, plan="UNSUPPORTED", alternative=ON_DEVICE, reason=(
                f"LDS sends {sent} (patch 0001 derives it from the mobile hint); the device's other form factors "
                "(XR on an Android XR device) are not reproduced"))  # fmt: skip

    def _js_stack(self) -> None:
        """V8's stack (--js-flags=--stack-size) from the device's recursion depth: an ARM64 Mac's or phone's frames are
        bigger than this build's x86-64 ones (Mac Chrome: 12957 frames of the capture probe and 3977 on a plain
        recursion counter, LDS Chromium 158 at V8's default 984 KB about 13890 and 4281). Blink only; never above V8's
        default (a smaller stack only). An ARM device on an ARM host keeps V8's own stack: its frames are the device's
        (a warmed-up recursion: 15551 on a MacBook, 15549 in Chrome 158 on another Mac, 13291 in LDS at the x86
        scale), and a warmed-up function's frames grow by another factor than the probe's on x86.
        An ARM device on an x86-64 host with patch 0115 gets ARM64's frames there (each tier's frame padded as ARM64's
        alignment pads it: a warmed-up recursion took 6 slots where ARM64 takes 8, the cold probe 10 for 12) and
        V8's own stack; the scale below stays for a build without it."""
        js = self.val("cpu", "js_engine")
        depth = js.get("recursion_depth") if isinstance(js, dict) else None
        if self.val("browser", "engine") != "blink" or not isinstance(depth, int) or depth <= 0:
            return
        arch_doc = self.docs.get(self.class_doc or "platform")
        arm = arch_doc is not None and doc_arch(arch_doc) == "arm"
        osn = os_name(arch_doc) if arch_doc else None
        stack = emulation.ANDROID_STACK_KB if osn == "android" else V8_STACK_KB
        if arm and emulation.ARM_HOST:
            self.env["js_stack_kb"] = stack  # the launch adds what LDS's environment takes (file_switches)
            self.row("browser", "cpu.js_stack", depth, stack, plan="INFO", reason=JS_STACK_ARM)
            return
        if arm and "arm64_frames" in self.host.features:
            # a Mac's renderer holds more of the stack than this host's before a page runs; another device's is
            # not measured (taken as this host's)
            base = emulation.V8_STACK_BASE
            held = base[osn] - base.get(self.host.host_os, base[osn]) if osn in base else 0
            kb = stack - round(held / 1024)
            self.env["js_stack_kb"], self.env["js_arm64_frames"] = kb, True
            self.row("browser", "cpu.js_stack", depth, kb, plan="INFO", reason=JS_STACK_ARM64_FRAMES)
            return
        kb = max(128, min(stack, round(V8_STACK_KB * depth / V8_DEPTH)))
        if kb < V8_STACK_KB:
            self.env["js_stack_kb"] = kb
            self.row("browser", "cpu.js_stack", depth, kb, plan="INFO", reason=JS_STACK_REASON)

    # ---- adapters -------------------------------------------------------------------------------------------
    def browser(self) -> None:
        b = self.cfg.browser
        self.env["follow_exit"] = b.follow_exit  # explicit: the browser profile's default is on
        langs = self.val("browser", "languages")
        locale = self.val("browser", "locale")
        tz = self.val("browser", "timezone")
        why = EXIT_PLACE if b.follow_exit else ""  # the session's exit decides them at start
        self.setenv("browser", "browser.languages", "languages", langs, b.languages or langs, reason=why)
        self.setenv("browser", "browser.locale", "locale", locale, b.locale or locale, reason=why)
        if b.timezone and not b.follow_exit:
            self.setenv("browser", "browser.timezone", "timezone", tz, b.timezone)
        else:  # location state, not a device trait: the session's exit decides (TZ and --lds-timezone at start)
            self.row("browser", "browser.timezone", tz, plan="INFO", reason=NETWORK_ZONE)
        hc = self.val("cpu", "logical_processors")
        why_hc = (
            "the reported count: below this host's CPU count the browser is held to as many logical CPUs "
            "(CPU affinity by default, at least 3; Linux and Windows, a build with patch 0093) and Web Workers "
            "run on them, else (macOS) a page timing parallel work sees this host's; the base profile's "
            "resource_limits.cpu_cores sets another count; SwiftShader's workers take the count (patch 0072)"
        )
        self.setenv("browser", "cpu.logical_processors", "hardware_concurrency", hc, hc, reason=why_hc)
        self._cpu_performance(hc)
        self._js_stack()
        self._device_memory()
        mobile = self.val("platform", "mobile")
        if isinstance(mobile, bool):
            self.setenv("browser", "platform.mobile", "mobile", mobile, mobile)
        touch, points = self.val("browser", "touch"), self.val("browser", "max_touch_points")
        if isinstance(touch, bool):
            self.setenv("browser", "browser.touch", "touch", touch, touch and points != 0)
        if isinstance(points, int) and points > 0:
            self.setenv("browser", "browser.max_touch_points", "max_touch_points", points, points)
        self._identity()
        self._media_hw()
        self._apis()
        # Another host's WebKit takes its own (engines.NOT_APPLIED).
        if not self.webkit_session or sys.platform == "linux":
            self._appearance()
        if not self.webkit_session:
            self._inputs()
            if self.val("browser", "engine") == "blink":
                self._surfaces()
                self._platform()
                self._webrtc_ice()
                self._trust_anchor_ids()
                self._privacy_defaults()
        self.compared("browser")

    def _appearance(self):
        # prefers-reduced-motion: the device's, else a device's default; never this host's (an RDP session: reduce)
        motion = self.val("browser", "reduced_motion")
        known = isinstance(motion, bool)
        self.env["reduced_motion"] = "reduce" if motion is True else "no-preference"
        how = "the session's GTK settings" if self.webkit_session else "stock --force-prefers-reduced-motion"
        self.row("browser", "browser.reduced_motion", motion if known else None, motion is True, key="reduced_motion",
                 reason=f"the device's ({how})" if known else REDUCED_MOTION_DEFAULT)  # fmt: skip
        # prefers-color-scheme: the device's, never this host's; a page's like-headless score counts a light one (a
        # dark MacBook's session in light: 31% where the device's Chrome gives 25%)
        scheme = self.val("browser", "color_scheme")
        how = "the session's GTK settings" if self.webkit_session else "patch 0013, --lds-color-scheme"
        look = scheme if scheme in ("light", "dark") else None
        self.setenv(
            "browser", "browser.color_scheme", "color_scheme", scheme, look, COLOR_SCHEME_REASON.format(how=how)
        )

    def _privacy_defaults(self) -> None:
        """What the device's browser sets by default where stock Chrome does not (Vanadium's patches): Do Not Track
        (0131), navigator.languages of one language beside a full Accept-Language (0134, ReduceAcceptLanguage) and the
        permissions it denies (0083 sensors, 0086 background sync; the user's blocked location): each from the
        capture, through Chromium's own pref, feature and content settings."""
        pdf = self.val("browser", "pdf_viewer")
        if isinstance(pdf, bool):  # Chrome 157 on Android 17 has its viewer, Vanadium not (0121)
            self.setenv("browser", "browser.pdf_viewer", "pdf_viewer", pdf, pdf, reason=PDF_REASON)
        extras = self.val("browser", "navigator_extras")
        if isinstance(extras, dict) and "do_not_track" in extras:
            dnt = extras["do_not_track"] == "1"
            self.env["do_not_track"] = dnt
            self.row("browser", "browser.do_not_track", extras["do_not_track"], dnt, key="do_not_track",
                     reason=DNT_REASON)  # fmt: skip
        langs, headers = self.val("browser", "languages"), self.val("browser", "http_headers")
        sent = next((v for k, v in (headers or {}).get("headers") or [] if k == "accept-language"), None)
        if isinstance(langs, list) and len(langs) == 1 and isinstance(sent, str) and "," in sent:
            self.env["reduce_accept_language"] = True
            for row, _ in self.rows:  # the languages row: what navigator.languages shows of them
                if row.parameter == "browser.languages":
                    row.reason = "; ".join(filter(None, [row.reason, REDUCED_LANGUAGES]))
        seen = self.val("capabilities", "permissions")
        if not isinstance(seen, dict):
            self.row("browser", "capabilities.permissions", None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        # camera and microphone: the verify grants them itself after its scan, as the device's page was granted them
        own = {k: v for k, v in seen.items() if k in emulation.CONTENT_SETTINGS and k not in ("camera", "microphone")}
        blocked = sorted(k for k, v in own.items() if v == "denied")
        if blocked:
            self.env["blocked_permissions"] = blocked
        # First-party storage-access query is granted on this Chromium; prompt cannot be applied.
        if own.get("storage-access") == "prompt":
            own = {k: v for k, v in own.items() if k != "storage-access"}
            self.row(
                "browser",
                "capabilities.permissions.storage_access",
                "prompt",
                plan="UNSUPPORTED",
                reason=STORAGE_ACCESS_FIRST_PARTY,
                alternative=ON_DEVICE,
            )
        self.row("browser", "capabilities.permissions", seen, own, key="blocked_permissions", reason=PERMISSIONS_REASON)

    def _trust_anchor_ids(self) -> None:
        """s7: a device ClientHello without Trust Anchor IDs (0xca34), as Brave's and Samsung Internet's 16 extensions
        where this build, as Chrome 158, sends 17: the stock feature switch (emulation.trust_anchor_ids). The captured
        hello decides; without one, what in the capture names Brave or Samsung Internet (_no_trust_anchor_ids). Its
        row (TLS_TAI) is checked against the session's own hello."""
        hello = self.val("browser", "tls_hello")
        exts = hello.get("extensions") if isinstance(hello, dict) else None
        if isinstance(exts, list):
            on = TRUST_ANCHOR_IDS in exts
            why = f"the device's ClientHello {'carries' if on else 'has no'} Trust Anchor IDs (0xca34)"
        elif who := _no_trust_anchor_ids(self.docs["browser"]):
            on, why = False, f"no captured ClientHello: {who}, whose ClientHello has no Trust Anchor IDs (0xca34)"
        else:
            on, why = True, "no captured ClientHello, and nothing in the capture names Brave or Samsung Internet"
        if not on:
            self.env["tls_trust_anchor_ids"] = False
        source = on if isinstance(exts, list) else None
        self.row("browser", TLS_TAI, source, on, key="tls_trust_anchor_ids",
                 reason=f"{why}: {TLS_TAI_ON if on else TLS_TAI_OFF}")  # fmt: skip

    def _webrtc_ice(self) -> None:
        """what a page learns from the session's ICE (the capture page's data-channel offer without STUN)
        against the device's: Chrome's one mDNS host candidate, from patch 0003's placeholder network where the
        session's proxy relays UDP; the capture page records it in the session too (report.observed)."""
        device = self.val("capabilities", "webrtc_ice")
        # what LDS gives, not the device's own addresses (a capture with the camera permission lists them)
        feats = self.host.features
        android = {"android_ice", "api_platform"} <= set(feats) and emulation.api_platform(
            self.presented()
        ) == "android"
        gives = ANDROID_ICE if android else MDNS_ICE
        differs = "" if device in (None, gives) else f"; the device's page saw {device}"
        if isinstance(device, dict) and device.get("types") == []:
            # no candidate at all without STUN: the device's policy sends no UDP but through a proxy (Vanadium's
            # default, its patch 0108), Chrome's own pref; a page's STUN server gets nothing either
            self.env["webrtc_policy"] = "disable_non_proxied_udp"
            self.row("browser", WEBRTC_ICE, device, device, reason=WEBRTC_ICE_NONE)
            self.rows[-1][0].mechanism = "NATIVE (Chrome's pref webrtc.ip_handling_policy)"
            self.rows[-1][0].accuracy = "bit_exact"  # no candidate, as the device's page got
            return
        if "webrtc_mdns_host" not in feats:  # an older build: no host candidate at all (default_public_interface_only)
            why = WEBRTC_ICE_OLD + differs
            self.row("browser", WEBRTC_ICE, device, MDNS_ICE, "UNSUPPORTED", reason=why, alternative=BUILD_ALT)
            self.rows[-1][0].mechanism = UNSUPPORTED
            return
        direct = "webrtc_mdns_direct" in feats
        why = WEBRTC_ICE_REASON if direct else WEBRTC_ICE_RELAY_ONLY
        if android:
            why += WEBRTC_ICE_ANDROID
        elif direct:
            why += WEBRTC_ICE_LAN if "lan_ice" in feats else WEBRTC_ICE_RESERVED
        self.row("browser", WEBRTC_ICE, device, gives, reason=why + differs)
        self.rows[-1][0].mechanism = WEBRTC_ICE_MECHANISM if direct else WEBRTC_ICE_MECHANISM_RELAY
        self.rows[-1][0].accuracy = "class"  # Chrome's own candidate lines; the address is the device class's

    def _apis(self) -> None:
        """The presented platform's web API set and what those APIs answer without a person, as the
        launch passes them (emulation.platform_flags), against the device's capture. Blink devices only: another
        engine's set is not Chromium's."""
        if self.val("browser", "engine") != "blink":
            return
        apis, answers = self.val("capabilities", "apis"), answers_view(self.val("capabilities", "answers"))
        source = {k: apis[k] for k in PLATFORM_APIS if isinstance(apis, dict) and isinstance(apis.get(k), bool)}
        own = {PLATFORM_APIS[k]: v for k, v in source.items()}
        keys = self.val("capabilities", "global_keys")
        for scope, key, feature in GLOBAL_KEY_APIS:
            if isinstance(keys, dict) and isinstance(keys.get(scope), list):
                own[feature] = key in keys[scope]
        if own and isinstance((self.host.build or {}).get("blink_features"), dict):
            self.env["api_features"] = own  # the device's own state, not the platform's (its field trials)
        try:
            keys = ("user_agent", "client_hints", "platform", "mobile", "api_features")
            env = BrowserEnvironmentConfig.model_validate({k: self.env[k] for k in keys if k in self.env})
        except ValidationError:
            env = BrowserEnvironmentConfig()
        table, feats = (self.host.build or {}).get("blink_features"), frozenset(self.host.features)
        on = emulation.api_set(env, table, feats, emulation.build_api_key(self.host.build))
        os_name = emulation.api_platform(env) or "linux"
        patched = os_name != "linux" and "api_platform" in feats
        lock = "TypeError" if patched and os_name == "android" else "valid"  # Android has no such permission
        extra = ["address", "icon"] if "ContactsManagerExtraProperties" in on else []
        want_answers = {
            "bluetooth.availability": patched if "WebBluetooth" in on else None,
            "contacts.properties": [*CONTACT_PROPERTIES, *extra] if "ContactsManager" in on else None,
            "digital_goods": "OperationError: unsupported context" if "DigitalGoods" in on else None,
            "permission.nfc": ("prompt" if patched else "denied") if "WebNFC" in on else "TypeError",
            "permission.keyboard-lock": lock,
            "permission.pointer-lock": lock,
            "permission.local-fonts": "valid" if "FontAccess" in on else "TypeError",
        }
        for parameter, key, seen, want in (
            ("capabilities.apis.platform", "api_platform", source, {k: PLATFORM_APIS[k] in on for k in source}),
            ("capabilities.answers", "api_answers", answers, want_answers),
        ):
            if not seen:
                self.row("browser", parameter, None, plan="NOT_REQUESTED", reason=NOT_CAPTURED_SC)
            elif not isinstance(table, dict):
                self.row("browser", parameter, seen, plan="UNSUPPORTED", reason=NO_API_TABLE, alternative=BUILD_ALT)
            elif key == "api_answers" and os_name != "linux" and not patched:
                why = "this Chromium build lacks LDS patch 0040 (feature api_platform): the APIs answer as on Linux"
                self.row("browser", parameter, seen, plan="UNSUPPORTED", reason=why, alternative=BUILD_ALT)
            else:
                want = {k: v for k, v in want.items() if k in seen}
                differ = sorted(k for k in want if seen[k] != want[k])
                why = API_SET.format(os=os_name) if key == "api_platform" else ANSWERS_REASON
                if differ:
                    cause = "this build cannot give it the device's" if key == "api_platform" else OWN_STATE
                    why += f"; the device differs in {', '.join(differ)} ({cause})"
                self.row("browser", parameter, seen, want, key=key, reason=why)

    def _media_hw(self) -> None:
        """MediaCapabilities.decodingInfo powerEfficient as on the device (patch 0022, --lds-media-hw): for the codecs
        this build decodes itself; the others (HEVC) stay unsupported here, as this build cannot play them."""
        dec = self.val("capabilities", "media_decoding")
        if not isinstance(dec, dict) or not dec:
            self.row("browser", "capabilities.media_decoding", dec, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        ours = {ct: r for ct, r in dec.items() if codec_of(ct) in BUILTIN_CODECS and isinstance(r, dict)}
        hw = sorted({str(codec_of(ct)) for ct, r in ours.items() if r.get("power_efficient") is True})
        want = {ct: r.get("power_efficient") is True for ct, r in ours.items() if r.get("supported") is True}
        if env_error("media_hw", hw) is None and want:
            self.env["media_hw"] = hw
            why = "powerEfficient as on the device: these codecs decode in hardware there (" + (", ".join(hw) or "none")
            why += "); decoding here stays this build's software decoders"
            self.row("browser", "capabilities.media_decoding", dec, want, key="media_hw", reason=why)
        other = {ct: r for ct, r in dec.items() if codec_of(ct) not in BUILTIN_CODECS}
        if other:
            why = "this build has no decoder of its own for these codecs: decodingInfo says unsupported"
            self.row("browser", "capabilities.media_decoding.other", other, plan="UNSUPPORTED", reason=why,
                     alternative=ON_DEVICE)  # fmt: skip

    def _device_memory(self) -> None:
        mem = self.val("cpu", "device_memory_gb")
        if mem is None:
            self.setenv("browser", "cpu.device_memory_gb", "device_memory", None, None)
            return
        build = self.host.build
        osn = os_name(self.docs["platform"]) if "platform" in self.docs else None
        allowed = chrome_ranges.device_memory_values(build["major"], osn) if build else ()
        if mem not in allowed:
            shown = ", ".join(f"{a:g}" for a in allowed) or "nothing"
            why = (
                f"Chrome {build['major']} on {osn} reports {shown}, not {mem:g}"
                if build
                else "no Chromium build is registered"
            )
            self.row(
                "browser", "cpu.device_memory_gb", mem, plan="UNSUPPORTED", reason=why, alternative="test on the device"
            )
            return
        self.setenv("browser", "cpu.device_memory_gb", "device_memory", mem, float(mem))

    def _foreign_engine(self) -> tuple[Any, Any] | None:
        """(family, engine) of a browser or platform source that is not Chrome on Blink, else None. The UA and platform
        come from the platform source: it must be Chrome too, not only the browser source."""
        browsers = [
            (_family(d), d.value("browser", "engine")) for d in (self.docs["browser"], self.docs.get("platform")) if d
        ]
        return next((b for b in browsers if b != ("chrome", "blink")), None)

    def _identity(self) -> None:
        ua, nav = self.val("platform", "user_agent"), self.val("platform", "navigator_platform")
        pdoc = self.docs.get("platform")
        if not self.cfg.browser.apply_identity:
            for name, v in (("platform.user_agent", ua), ("client_hints", None), ("platform.navigator_platform", nav)):
                self.row("browser", name, v, plan="NOT_REQUESTED", reason="identity not applied (profile setting)")
            return
        bad = self._foreign_engine()
        if pdoc is None:
            for name, v in (("platform.user_agent", ua), ("client_hints", None), ("platform.navigator_platform", nav)):
                self.row(
                    "browser",
                    name,
                    v,
                    plan="UNSUPPORTED",
                    reason="the platform source snapshot is missing",
                    alternative="test on the device or use a compatibility preset template",
                )
            return
        if bad:
            # Chromium presents the captured UA string and navigator.platform exactly, and an empty Client Hints set so
            # navigator.userAgentData leaks no Chromium brand (verified: --user-agent alone keeps the build's brands).
            # The engine stays Blink: navigator.vendor ("Google Inc."), the userAgentData property itself and WebKit
            # JS/DOM behaviour cannot be reproduced without being a different browser.
            fam, eng = bad
            who = fam or "this browser"
            blink = eng == "blink"  # Edge/Brave/Opera: the engine matches, only the brand and version do not
            self.setenv(
                "browser",
                "platform.user_agent",
                "user_agent",
                ua,
                ua,  # verbatim: a foreign UA is not a plain Chrome UA, so its version is not this build's
                reason=f"the string verbatim; {who} is Chromium-based but not this build"
                if blink
                else f"the string verbatim; the engine stays Chromium ({who} on {eng or '?'} is not reproduced: "
                "navigator.vendor and JS/DOM behaviour differ)",
            )
            # platform matches the OS (userAgentData.platform stays consistent with the UA); brands stay empty
            ch_os = chrome_ranges.CH_PLATFORMS.get(os_name(pdoc) or "", "")
            self.env["client_hints"] = ClientHints(
                brands=[], full_version_list=[], platform=ch_os, mobile=bool(self.val("platform", "mobile"))
            ).model_dump()
            if blink and (own := _own_client_hints(pdoc, fam)):
                # a Chromium-based browser (Samsung Internet, Edge, Opera): its Client Hints as captured, its brand
                # list verbatim with the UA's version (patch 0001's explicit lists); an empty list would read as a bot
                self.setenv("browser", "client_hints", "client_hints", None, own.model_dump(),
                            reason=f"{who}'s Client Hints as captured (its brand list verbatim, as its UA); the engine "
                            "stays this build's Chromium")  # fmt: skip
            elif eng == "webkit" and self.host.webkit:  # a WebKit session: the engine has no Client Hints either
                why = f"{who} and WebKit expose no Client Hints"
                self.row("browser", "client_hints", None, plan="INFO", reason=why)
            else:
                self.row(
                    "browser",
                    "client_hints",
                    None,
                    plan="UNSUPPORTED",
                    reason=f"LDS will not forge {who}'s Client Hints brand; navigator.userAgentData is emptied instead"
                    if blink
                    else f"{who} exposes no Client Hints; LDS empties navigator.userAgentData so no Chromium brand "
                    "leaks, but cannot remove the property itself",
                    alternative=ON_DEVICE,
                )
            self.setenv("browser", "platform.navigator_platform", "platform", nav, nav)
            if eng == "webkit":  # navigator.vendor is "Apple Computer, Inc." on Safari; Blink reports "Google Inc."
                self.setenv(
                    "browser",
                    "platform.vendor",
                    "vendor",
                    "Apple Computer, Inc.",
                    "Apple Computer, Inc.",
                    reason="navigator.vendor (--lds-vendor)",
                )
            return
        self.setenv(
            "browser",
            "platform.user_agent",
            "user_agent",
            ua,
            placeholder_ua(ua) if ua else None,
            reason="Chrome's version is the running build's ({major}/{full})",
        )
        osn = os_name(pdoc)
        ch_platform = chrome_ranges.CH_PLATFORMS.get(osn or "")
        if ch_platform and "ch_build_grease" not in self.host.features:
            self.row(
                "browser",
                "client_hints",
                None,
                plan="UNSUPPORTED",
                reason="this Chromium build lacks the verified LDS patch feature ch_build_grease: LDS sends no brand "
                "list of its own, and without it the build would send none",
                alternative=BUILD_ALT,
            )
        elif ch_platform:
            ch: dict[str, Any] = {  # no brands: the build sends its own, with the GREASE entry and order of its major
                "platform": ch_platform,
                "platform_version": str(self.val("platform", "os_version") or ""),
                "architecture": str(self.val("platform", "architecture") or ""),
                "bitness": str(self.val("platform", "bitness") or ""),
                "model": str(self.val("platform", "model") or ""),
                "mobile": bool(self.val("platform", "mobile")),
            }
            ua_data = self.val("platform", "ua_data")
            high = ua_data.get("high_entropy") if isinstance(ua_data, dict) else None
            high = high if isinstance(high, dict) else {}
            ch["wow64"] = high.get("wow64") is True  # 32-bit Chrome on 64-bit Windows
            # the device's Google Chrome (its brand captured, not a Chromium build's): its lists as this build's version
            # sends them, Google Chrome, Chromium and the GREASE entry in the order of its major (patch 0060)
            fam = self.docs["browser"].obs("browser", "family") if "browser" in self.docs else None
            chrome = fam is not None and fam.value == "chrome" and "brands" in (fam.source or "") and not fam.note
            if chrome and "ch_brand" in self.host.features:
                ch["brand"] = "Google Chrome"
                why = "brands are Google Chrome's as this build's version sends them (Google Chrome, Chromium and the "
                why += "GREASE entry in the order of its major, patch 0060); platform values from the device"
            else:
                why = "brands are this build's own (Chromium and its GREASE entry); platform values from the device"
            why += "; " + self._full_version(ch, high)
            self.setenv("browser", "client_hints", "client_hints", None, ch, reason=why)
            self._form_factors(ch["mobile"])
            if ch.get("brand") == "Google Chrome" and ch_platform == "Android" and ch["model"] == "K":
                self.row("browser", "network.client_data", None, plan="INFO", reason=(
                    "Chrome's brand with the reduced User-Agent's hints (model K, Android 10.0.0): a fork, Vanadium "
                    "(its patches 0135, 0167), which fetches no variations seed and sends no X-Client-Data; neither "
                    "does the session (emulation.reduced_hints)"))  # fmt: skip
            elif ch.get("brand") == "Google Chrome":  # its variations (lds.services.variations)
                state = (
                    "its form factor, CPU, OS version and model (patch 0073)"
                    if "variations_client" in self.host.features
                    else "this host's form factor, CPU and OS version (no patch 0073)"
                )
                self.row("browser", "network.client_data", None, plan="INFO", reason=(
                    "Google Chrome's variations: the seed Google serves Chrome stable of this platform, fetched "
                    f"through the session's network, applied with {state} and the session's own entropy, so it joins "
                    "the studies Chrome on the device would and sends their X-Client-Data to Google's domains; none "
                    "before a seed was fetched once. Chrome's request-integrity headers (X-Browser-Validation) stay "
                    "absent: Google's closed code"))  # fmt: skip
        else:
            self.row("browser", "client_hints", None, plan="UNSUPPORTED", reason=f"no Client Hints platform for {osn}")
        allowed = chrome_ranges.NAVIGATOR_PLATFORMS.get(osn or "", ())
        if nav is not None and nav not in allowed:
            self.row(
                "browser",
                "platform.navigator_platform",
                nav,
                plan="UNSUPPORTED",
                reason=f"Chrome on {osn} reports {' or '.join(allowed) or 'no such value'}, not {nav!r}",
            )
        else:
            self.setenv("browser", "platform.navigator_platform", "platform", nav, nav)

    def display(self) -> None:
        d = self.cfg.display
        if d.source == "host":  # offered only where this host runs the profile's platform (host_choices)
            what = "screen, window, pixel ratio and refresh rate"
            self.row("display", "display.source", None, "host", plan="INFO", reason=HOST_DIMENSION.format(what=what))
            return

        def size(prefix: str) -> dict[str, int] | None:
            w, h = self.val("display", f"{prefix}_width"), self.val("display", f"{prefix}_height")
            return {"width": w, "height": h} if isinstance(w, int) and isinstance(h, int) else None

        screen, viewport = size("screen"), size("inner")
        self.setenv("display", "display.screen", "screen", screen, d.screen.model_dump() if d.screen else screen)
        self.setenv(
            "display", "display.viewport", "viewport", viewport, d.viewport.model_dump() if d.viewport else viewport
        )
        dpr = self.val("display", "device_pixel_ratio")
        self.setenv("display", "display.device_pixel_ratio", "device_scale_factor", dpr, d.device_scale_factor or dpr)
        depth = self.val("display", "color_depth")
        self.setenv("display", "display.color_depth", "color_depth", depth, depth)
        rate = self.val("display", "refresh_rate_hz")
        fps = self._frame_rate(rate)
        self.setenv(
            "display",
            "display.refresh_rate_hz",
            "max_fps",
            rate,
            fps,
            reason="the device's frame rate: exactly with patch 0049 (--lds-frame-rate); patch 0016 alone only "
            "lowers it (a host display that draws slower keeps its own rate)",
        )
        if not self.webkit_session:
            self._screen_window(self.env.get("screen"))
        if not self.webkit_session:
            self._display_color()
        for name in (
            ()
            if not self.webkit_session
            else ("avail_width", "avail_height", "outer_width", "outer_height", "color_gamut", "dynamic_range",
                  "orientation")
        ):  # fmt: skip
            self.row(
                "display",
                f"display.{name}",
                self.val("display", name),
                plan="INFO",
                reason="not applied: LDS has no mechanism for it",
                alternative=ON_DEVICE,
            )
        self.compared("display")

    def _frame_rate(self, rate: Any) -> int | None:
        """The display's rate. refresh_rate_hz is the median interval: on a clock of whole milliseconds (Safari,
        Firefox) 16 or 17 ms, so 62.5 or 58.8 for a 60 Hz panel. There such a median stands for the usual rate whose
        interval rounds to it. display.frame_pacing (collector 1.19.0) has the rate over the whole span, within a few
        percent of the panel's on that clock and within one on a finer clock."""
        doc = self.docs.get("display")
        clock = doc.conditions.timer_resolution_ms if doc else None
        coarse = clock is not None and clock >= 0.9
        usual = (24, 30, 48, 50, 60, 75, 90, 100, 120, 144, 165, 240)
        pacing = self.val("display", "frame_pacing")
        hz = pacing.get("hz") if isinstance(pacing, dict) else None
        if isinstance(hz, int | float) and not isinstance(hz, bool) and 1 <= hz <= 1000:
            nearest = min(usual, key=lambda r: abs(r - hz))
            return nearest if abs(nearest - hz) <= nearest * (0.05 if coarse else 0.01) else round(hz)
        if not isinstance(rate, int | float) or isinstance(rate, bool) or rate <= 0:
            return None
        if coarse:
            interval = round(1000 / rate)
            near = [r for r in usual if abs(1000 / r - interval) < 1]
            if near:
                return min(near, key=lambda r: abs(1000 / r - interval))
        return round(rate)

    def _display_color(self) -> None:
        """patch 0049: the device's gamut and HDR, else its class's (emulation.display_color)."""
        gamut, hdr = self.val("display", "color_gamut"), self.val("display", "dynamic_range")
        if gamut in ("srgb", "p3", "rec2020") and hdr in ("high", "standard"):
            self.env["display_color"] = {"gamut": gamut, "hdr": hdr == "high"}
            self.row("display", "display.color_gamut", gamut, gamut, key="display_color", reason=DISPLAY_REASON)
            self.row("display", "display.dynamic_range", hdr, hdr, key="display_color", reason=DISPLAY_REASON)
            return
        cls = emulation.display_color(self.presented())
        for name in ("color_gamut", "dynamic_range"):
            if cls is None:
                self.row("display", f"display.{name}", None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
                continue
            want = cls.gamut if name == "color_gamut" else "high" if cls.hdr else "standard"
            why = f"{DISPLAY_REASON}; {NOT_CAPTURED}: the class's"
            self.row("display", f"display.{name}", None, want, key="display_color_class", reason=why)

    def presented(self) -> BrowserEnvironmentConfig:
        """The identity and form factor resolved so far (the OS a session presents decides its platform's defaults),
        and its languages (the class voices and keyboard layout are its language's)."""
        keys = ("user_agent", "client_hints", "platform", "mobile", "touch", "screen", "viewport", "browser_controls",
                "languages")  # fmt: skip
        try:
            return BrowserEnvironmentConfig.model_validate({k: self.env[k] for k in keys if k in self.env})
        except ValidationError:
            return BrowserEnvironmentConfig()

    def _x11_outside(self, rect: dict[str, Any]) -> bool:
        """a desktop's rect left of or above the primary screen, which a Linux host's X screen (Xvfb's root
        at 0,0) cannot hold: Chromium there reports such a window at 0,0 and 0x0, smaller than its view."""
        return self.host.host_os == "linux" and not self.presented().mobile and min(rect["x"], rect["y"]) < 0

    def _keyed(self, key: str) -> None:
        """The last row's mechanism and accuracy key (an applied value whose accuracy differs from its env key's)."""
        self.rows[-1] = (self.rows[-1][0], key)

    def _screen_window(self, screen: dict[str, int] | None) -> None:
        """patch 0041: the available area, the window and the screen's name and orientation; a phone's
        toolbar, keyboard and orientation lock. Unmeasured parts are the class's, said in the row."""

        def v(name: str) -> Any:
            return self.val("display", name)

        def ints(*xs: Any) -> bool:
            return all(isinstance(x, int) and not isinstance(x, bool) for x in xs)

        env = self.presented()
        resized = screen is not None and (screen["width"], screen["height"]) != (v("screen_width"), v("screen_height"))
        inner = self.env.get("viewport")
        new_view = inner is not None and (inner["width"], inner["height"]) != (v("inner_width"), v("inner_height"))
        aw, ah, ax, ay = v("avail_width"), v("avail_height"), v("avail_left"), v("avail_top")
        area = None
        if ints(aw, ah):
            whole = screen is not None and (aw, ah) == (screen["width"], screen["height"])  # at 0,0, as a phone's
            known = ints(ax, ay) or whole
            area = {"x": ax if ints(ax, ay) else 0, "y": ay if ints(ax, ay) else 0, "width": aw, "height": ah}
            why = (
                ""
                if ints(ax, ay)
                else "the whole screen, at 0,0"
                if whole
                else ("availLeft/availTop " + NOT_CAPTURED_SC3 + ": taken as 0,0")
            )
            source = {"x": ax, "y": ay, "width": aw, "height": ah}
            if resized and screen:
                area = (emulation.screen_avail(env) or ScreenArea(x=0, y=0, **screen)).model_dump()
                why, known = "the work area of the profile's screen", True
            if self._x11_outside(area):
                self.row("display", "display.avail", source, plan="UNSUPPORTED", reason=X11_ORIGIN % "available area",
                         alternative=X11_ORIGIN_ELSEWHERE)  # fmt: skip
                area = None
            elif not self.setenv("display", "display.avail", "screen_avail", source, area, reason=why):
                area = None
            elif not known:
                self._keyed("screen_avail_size")
        elif (cls := emulation.screen_avail(env)) is not None:
            why = f"{NOT_CAPTURED_SC3}: the class's ({'Chrome on Android' if env.mobile else 'Windows taskbar'})"
            self.row("display", "display.avail", None, cls.model_dump(), key="screen_avail_class", reason=why)
        else:
            self.row("display", "display.avail", None, plan="NOT_REQUESTED", reason="not captured on the device")
        ow, oh, sx, sy = v("outer_width"), v("outer_height"), v("screen_x"), v("screen_y")
        outer = {"x": sx, "y": sy, "width": ow, "height": oh}
        avail_area = ScreenArea(**area) if area else None
        if env.mobile and screen:
            want = {"x": 0, "y": 0, **screen}
            why = PHONE_WINDOW + ("" if outer in (want, {**want, "x": None, "y": None}) else "; the device differs")
            self.row("display", "display.outer", outer, want, key="mobile_window", reason=why)
        elif (resized or new_view) and inner:
            frame = emulation.desktop_window(env.model_copy(update={"screen_avail": avail_area}))
            window = frame.model_dump() if frame else {"x": 0, "y": 0, **inner}
            self.setenv(
                "display", "display.outer", "window", outer, window, reason="the profile's viewport in its OS frame"
            )
        elif (
            ints(ow, oh)
            and (ow, oh) == (v("inner_width"), v("inner_height"))
            and (not screen or (ow, oh) != (screen["width"], screen["height"]))
            and (framed := emulation.desktop_window(env.model_copy(update={"screen_avail": avail_area}))) is not None
        ):  # LD8: a window of only its page outside fullscreen (no browser bars), as headless Chrome's
            self.env["window"] = framed.model_dump()
            self.row("display", "display.outer", outer, self.env["window"], key="window_frame", reason=FRAMELESS)
        elif ints(ow, oh):
            known = ints(sx, sy)
            pos = (sx, sy) if known else ((area or {}).get("x", 0), (area or {}).get("y", 0))
            window = {"x": pos[0], "y": pos[1], "width": ow, "height": oh}
            why = "" if known else "screenX/screenY " + NOT_CAPTURED_SC3 + ": the available area's corner"
            if self._x11_outside(window):
                self.row("display", "display.outer", outer, plan="UNSUPPORTED", reason=X11_ORIGIN % "window",
                         alternative=X11_ORIGIN_ELSEWHERE)  # fmt: skip
                # the device's window size at the shown screen's available corner (Chromium's own 10,10 leaves a
                # screen-wide window 10 px past its right edge)
                at = emulation.screen_avail(env) or ScreenArea(x=0, y=0, width=1, height=1)
                if screen and at.x + ow <= screen["width"] and at.y + oh <= screen["height"]:
                    self.env["window"] = {"x": at.x, "y": at.y, "width": ow, "height": oh}
            elif self.setenv("display", "display.outer", "window", outer, window, reason=why) and not known:
                self._keyed("window_size")
        orientation, angle = v("orientation"), v("orientation_angle")
        turned = angle in (90, 180, 270) and ints(angle) and "screen_rotation" in self.host.features
        if screen and isinstance(orientation, str):
            tall = screen["height"] > screen["width"]
            # a phone is portrait at 0 (90, 270: landscape), its 180 and 270 the secondary sides; a desktop monitor's
            # angle at the start is primary whatever it is, as Chrome's GetOrientationTypeForDesktop has it (patch 0041)
            second = turned and angle >= 180 and env.mobile
            want_o = f"{'portrait' if tall else 'landscape'}-{'secondary' if second else 'primary'}"
            differs = "" if orientation == want_o else f"; the device reported {orientation}"
            why = f"the screen's orientation by its size, angle {angle if turned else 0}{differs}"
            self.row("display", "display.orientation", orientation, want_o, key="screen", reason=why)
        if ints(angle) and angle in (0, 90, 180, 270):  # the angle at the start (--lds-screen-rotation)
            if turned:
                self.env["screen_rotation"] = angle
            if angle and not turned:
                self.row("display", "display.orientation_angle", angle, plan="UNSUPPORTED",
                         reason="this build has no patch 0041 screen_rotation: its screen is at angle 0")  # fmt: skip
            else:
                self.row("display", "display.orientation_angle", angle, angle,
                         key="screen_rotation" if angle else "screen", reason=ROTATION_REASON)  # fmt: skip
        self._screens(screen)
        for name in ("screen_label", "screen_internal"):
            seen = v(name)
            if isinstance(seen, str | bool):
                self.setenv("display", f"display.{name}", name, seen, seen)
            else:
                why = NOT_CAPTURED_SC3 + "; it needs the window-management permission granted first"
                self.row("display", f"display.{name}", None, plan="NOT_REQUESTED", reason=why)
        if not env.mobile:
            return
        units = v("viewport_units")
        if isinstance(units, dict) and all(_number(units.get(u)) for u in ("svh", "lvh")):
            top = round(units["lvh"] - units["svh"])
            if top > 0:
                self.env["browser_controls"] = top
            small = inner["height"] if new_view and inner else units["svh"]
            want_u = {"svh": small, "lvh": small + max(top, 0), "dvh": small}
            self.row("display", "display.viewport_units", units, want_u, key="browser_controls",
                     reason=CONTROLS_CAPTURED.format(top=top))  # fmt: skip
        elif (top := emulation.browser_controls(env)) and inner:
            h = inner["height"]
            self.row("display", "display.viewport_units", None, {"svh": h, "lvh": h + top, "dvh": h},
                     key="browser_controls", reason=CONTROLS_CLASS.format(top=top))  # fmt: skip
        # patch 0130: Chrome on Android lays a page out in its screen's pixels, so its visual viewport is fractional
        # (a Pixel 9a's 1080x1915 at 2.625: 411.43x729.52); the view in those pixels where the captured viewport is
        # their whole CSS pixels (innerWidth/innerHeight round down)
        features, dpr = v("media_features"), self.env.get("device_scale_factor")
        vv = features.get("visual_viewport") if isinstance(features, dict) else None
        if isinstance(vv, dict) and vv.get("scale") == 1 and inner and dpr:
            px = {k: round(vv[k] * dpr) for k in ("width", "height") if _number(vv.get(k))}
            if len(px) == 2 and all(int(px[k] / dpr) == inner[k] for k in px):
                self.env["viewport_pixels"] = px
        if osk := emulation.virtual_keyboard(env):
            self.row(
                "display", "display.virtual_keyboard", None, osk, plan="INFO", reason=KEYBOARD_INFO.format(osk=osk)
            )
        if emulation.android(env):
            self.row("display", "display.orientation_lock", None, plan="INFO", reason=LOCK_INFO)

    def _screens(self, screen: dict[str, int] | None) -> None:
        """Patch 0041: one screen with --lds-screen (isExtended false whatever this host's
        monitors), or the device's several from getScreenDetails() (--lds-screens, isExtended true)."""
        ext, many = self.val("display", "extended"), self.val("display", "screens")
        details = screen_details(many, screen)
        if details and self._x11_outside(next(d.rect for d in details if d.current).model_dump()):
            self.row("display", "display.screens", many, plan="UNSUPPORTED", reason=X11_ORIGIN % "current screen",
                     alternative=X11_ORIGIN_ELSEWHERE)  # fmt: skip
            self.row("display", "display.extended", ext, plan="UNSUPPORTED", reason=X11_ORIGIN % "current screen",
                     alternative=X11_ORIGIN_ELSEWHERE)  # fmt: skip
        elif details and "screens" in self.host.features:
            self.env["screens"] = [d.model_dump() for d in details]
            self.row("display", "display.screens", many, screens_view(details), key="screens", reason=SCREENS_REASON)
            self.row("display", "display.extended", ext, True, key="screens", reason=SCREENS_REASON)
        elif ext is True:
            why = (
                "the device had several screens; LDS shows them from a capture of getScreenDetails() (the "
                "window-management permission granted before it, collector 1.12) with patch 0041's screens"
                if not details
                else "this build has no patch 0041 screens: one screen"
            )
            self.row("display", "display.extended", True, plan="UNSUPPORTED", reason=why)
        elif ext is False and screen:
            self.row("display", "display.extended", False, False, key="screen_single", reason=SINGLE_SCREEN)

    def _inputs(self) -> None:
        """The primary and every pointer and hover, a press (on a phone, a touch: patch 0042) and the
        keyboard layout map (patch 0043), as the device reported them."""

        def v(name: str) -> Any:
            return self.val("browser", name)

        for name, ok in (("pointer", str), ("hover", bool), ("any_pointer", list), ("any_hover", bool)):
            seen = v(name)
            if isinstance(seen, ok):
                self.setenv("browser", f"browser.{name}", name, seen, seen)
        env = self.presented()
        layout = v("keyboard_layout")
        if isinstance(layout, dict):
            self.setenv("browser", "browser.keyboard_layout", "keyboard_layout", layout, layout)
        elif emulation.android(env) and self.val("browser", "engine") == "blink":
            self.row("browser", "browser.keyboard_layout", None, {}, key="keyboard_layout_class",
                     reason="not captured (collector 1.3.0): Chrome on Android reports an empty map")  # fmt: skip
        elif self.val("browser", "engine") == "blink" and (cls := emulation.keyboard_layout(env)) is not None:
            self.row("browser", "browser.keyboard_layout", None, cls, key="keyboard_layout_class",
                     reason="not captured: the layout a person of the session's language has on its OS ("
                     "Windows' own tables or XKB's, scripts/keyboard_layouts.py; a US Mac keyboard on macOS), "
                     "not this host's")  # fmt: skip
        if not (env.mobile and emulation._touch(env)):
            return
        tap, t = v("tap"), None
        if isinstance(tap, dict) and tap.get("pointer_type") == "touch":
            try:
                radius, force = max(0.5, float(tap["width"]) / 2), min(1.0, max(0.01, float(tap["pressure"])))
                t = TouchInput(radius=radius, force=force, offset_x=int(tap["offset_x"]), offset_y=int(tap["offset_y"]))
            except (KeyError, TypeError, ValueError, ValidationError):
                t = None
        if t is not None:  # the device's press
            self.env["touch_input"] = t.model_dump()
        d = t or emulation.touch_input(env)
        if d is not None:
            want = {"pointer_type": "touch", "width": d.radius * 2, "height": d.radius * 2, "pressure": d.force,
                    "offset_x": d.offset_x, "offset_y": d.offset_y}  # fmt: skip
            if t is not None:
                self.row("browser", "browser.tap", tap, want, key="touch_input", reason=TAP_REASON)
            else:
                why = f"{TAP_REASON}; not captured (collector 1.3.0): Chrome on Android's class values"
                self.row("browser", "browser.tap", None, want, key="touch_input_class", reason=why)
        if emulation.android(env):
            self.row("browser", "browser.soft_keyboard", None, plan="INFO", reason=SOFT_KEYS_INFO)

    def _surfaces(self) -> None:
        """patches 0044-0048: the device's sensors, battery, link, cameras' facing, voices and
        WebAuthn answers from the capture (collector 1.4.0), else its class's; each row requests what the session's own
        capture will show."""

        def v(name: str) -> Any:
            return self.val("capabilities", name)

        env = self.presented().model_copy(update={"noise_seed": self.cfg.noise_seed, "battery": "host"})
        phone = env.mobile
        # sensors: which the device has (Generic Sensor classes that delivered), a phone's pose at rest
        seen, cls = v("sensors"), emulation.sensors(env)
        shape = sensor_shape(seen)
        if shape is not None and isinstance(shape.get("generic"), dict):
            g = shape["generic"]
            types = [t for t, on in (("accelerometer", shape["motion"] == "stream"),
                                     ("gyroscope", g.get("Gyroscope") == "reading"),
                                     ("magnetometer", shape["absolute"])) if on]  # fmt: skip
            pose = {"beta": cls.beta, "gamma": cls.gamma, "alpha": cls.alpha}
            s = SensorSet.model_validate({"types": types if "accelerometer" in types else [], **pose})
        else:
            s = cls
        # the device's browser denies them (Vanadium's default, its patch 0083): blocked here too (_privacy_defaults)
        perms = v("permissions")
        blocked = isinstance(perms, dict) and all(perms.get(k) == "denied" for k in emulation.SENSOR_PERMISSIONS)
        if blocked:
            s = s.model_copy(update={"types": []})
        self.env["sensors"] = s.model_dump()
        want = predicted_sensors(s, blocked)
        why = SENSORS_REASON + (POSE_CLASS if s.types else "")
        if shape is None:
            why += "; " + NOT_CAPTURED_SC5 + ": the class's"
        elif shape != want:
            why += "; the device differs in " + ", ".join(sorted(k for k in want if shape.get(k) != want[k]))
        self.row("browser", "capabilities.sensors", shape, want, key="sensors", reason=why)
        # battery: the level and state the device was in (collector 1.4.0, else the capture's conditions), discharging
        # (charging) at its class's rate
        b = battery_view(v("battery"))
        raw = v("battery") if isinstance(v("battery"), dict) else {}
        snap = self.docs.get("capabilities")
        cond = battery_view(snap.conditions.battery if snap else None) if b is None else None
        seen_b = b or cond
        if seen_b is not None and isinstance(seen_b["charging"], bool):
            desk = seen_b["charging"] and seen_b["level"] >= 1 and not phone
            rate = 0 if desk else CHARGE_RATE[seen_b["charging"]] if phone else LAPTOP_DISCHARGE
            if b is not None:
                times = raw.get("discharging_time") is not None or raw.get("charging_time") not in (None, 0)
            else:  # the conditions have no times: Chrome on Android shows none, a laptop's OS estimates them
                times = not emulation.android(env) and not desk
            level = max(seen_b["level"], 0.01)
            bat = BatteryStatus(level=level, charging=seen_b["charging"], rate=rate, times=times)
        else:
            bat = emulation.battery_status(env) or BatteryStatus(level=1, charging=True)
        self.env["battery_status"] = bat.model_dump()
        why = BATTERY_MAINS if bat.charging and bat.level >= 1 else BATTERY_REASON.format(rate=bat.rate)
        if b is None:
            why += f"; {NOT_CAPTURED_SC5}: " + (BATTERY_CONDITIONS if cond else "the class's")
        self.row("browser", "capabilities.battery", seen_b, predicted_battery(bat), key="battery_status", reason=why)
        # the link: what the device's browser exposes (type and downlinkMax on Android)
        c = v("connection")
        link = None
        if isinstance(c, dict) and isinstance(c.get("type"), str):
            kind = c["type"] if c["type"] in ("wifi", "cellular", "ethernet", "bluetooth") else "unknown"
            link = Connection(type=kind, downlink_max=c.get("downlink_max"))
        elif c is None and emulation.connection(env):
            link = emulation.connection(env)
        if link is not None:
            self.env["connection"] = link.model_dump()
            seen_c = {"type": c.get("type"), "downlink_max": c.get("downlink_max")} if isinstance(c, dict) else None
            why = CONNECTION_REASON + ("" if seen_c else "; " + NOT_CAPTURED_SC5 + ": Chrome on Android on Wi-Fi")
            self.row("browser", "capabilities.connection", seen_c, link.model_dump(), key="connection", reason=why)
        # the window scale of the device's own SYN (the capture page's echo): Android vendors size tcp_rmem themselves
        syn = self.val("browser", "tcp_syn")
        scale = syn.get("window_scale") if isinstance(syn, dict) else None
        wifi = not (link and link.type == "cellular")  # mobile data: the carrier's buffers, not the vendor's
        if self.val("platform", "os_family") == "android" and scale in (9, 10) and wifi:
            self.env["tcp_window_scale"] = scale  # the network.tcp_fingerprint row names the signature it picks
        # cameras: which way each named camera of the device looks
        devices = v("media_devices")
        cams = [d for d in devices if isinstance(d, dict)] if isinstance(devices, list) else []
        facing = {
            d["label"]: d["facing"]
            for d in cams
            if d.get("kind") == "videoinput" and d.get("label") and d.get("facing") in ("user", "environment")
        }
        if facing:
            self.env["camera_facing"] = facing
            front = emulation.front_facing(facing)  # what the session's one camera shows
            self.row("browser", "capabilities.media_devices", devices, front, key="camera_facing", reason=FACING_REASON)
        else:
            named = any(d.get("kind") == "videoinput" and d.get("label") for d in cams)
            why = (
                NOT_CAPTURED_SC5
                if devices is None
                else "the device's cameras report no facing mode (as on macOS and Windows): nothing to turn; the "
                "session lists the device's names (its camera as a file camera, patch 0065; its microphones and "
                "speakers, 0066), the microphones in the device's order (Chrome's ranking pref when its user picked "
                "one: the microphone before the default entry)"
                if named
                else "the capture saw no camera's name (no camera permission)"
            )
            self.row("browser", "capabilities.media_devices", devices, plan="NOT_REQUESTED", reason=why)
        # the cameras' modes (capture page 6): a Chromium file camera's formats (0067); WebKit takes them from the doc
        modes = camera_modes(v("camera_modes"), self.val("platform", "os_family"), v("camera_default"))
        android = self.val("platform", "os_family") == "android"
        major = self._chrome_major()
        old_chrome = bool(android and isinstance(major, int) and 140 <= major < 157)
        old_why = CAMERA_OLD_CHROME.format(major=major) if old_chrome else ""
        if modes:
            self.env["camera_formats"] = {label: m["modes"] for label, m in list(modes.items())[:16]}
            listed = {k: m["modes"] for k, m in modes.items()}
            if old_chrome:
                self.row("browser", "capabilities.camera_modes", listed, plan="UNSUPPORTED", reason=old_why,
                         alternative=ON_DEVICE)  # fmt: skip
            else:
                self.row("browser", "capabilities.camera_modes", listed, self.env["camera_formats"],
                         key="camera_formats", reason=CAMERA_MODES_REASON)  # fmt: skip
        # a phone captured upright: its frames came turned, which a build without patch 0110 does not do
        upright = isinstance(v("camera_default"), dict) and _portrait(v("camera_default"))
        unturned = upright and android and "camera_rotation" not in self.host.features
        # page 7: getUserMedia({video: true}) (Chrome's 640x480 among the modes above) and the ImageCapture state
        if (first := camera_default_view(v("camera_default"))) is not None and modes:
            if unturned:
                self.row("browser", "capabilities.camera_default", first, plan="UNSUPPORTED", reason=CAMERA_UNTURNED,
                         alternative=BUILD_ALT)  # fmt: skip
            elif old_chrome:
                self.row("browser", "capabilities.camera_default", first, plan="UNSUPPORTED", reason=old_why,
                         alternative=ON_DEVICE)  # fmt: skip
            else:
                self.row("browser", "capabilities.camera_default", first, first, key="camera_formats",
                         reason=CAMERA_DEFAULT_REASON)  # fmt: skip
        # each request's answer, native or scaled, as the session's own capture page asks it
        if (answers := camera_answers(v("camera_modes"), v("camera_default"))) is not None and modes:
            contested = camera_ladder_contested(
                v("camera_modes"), self.val("platform", "os_family"), v("camera_default")
            )
            if unturned:
                self.row("browser", "capabilities.camera_answers", answers, plan="UNSUPPORTED",
                         reason=CAMERA_UNTURNED, alternative=BUILD_ALT)  # fmt: skip
            elif old_chrome:
                self.row("browser", "capabilities.camera_answers", answers, plan="UNSUPPORTED", reason=old_why,
                         alternative=ON_DEVICE)  # fmt: skip
            elif contested:
                self.row(
                    "browser",
                    "capabilities.camera_answers",
                    answers,
                    plan="UNSUPPORTED",
                    reason=CAMERA_CONTESTED.format(detail=contested),
                    alternative=CAMERA_CONTESTED_ALT,
                )
            else:
                self.row("browser", "capabilities.camera_answers", answers, answers, key="camera_formats",
                         reason=CAMERA_ANSWERS_REASON)  # fmt: skip
        # the cameras' controls Chromium's ImageCapture has (0096); a WebKit session's are Safari's (webkit())
        photos = camera_photos(v("camera_modes"), v("camera_default"))
        if want := {k: x for k, state in photos.items() if (x := chromium_photo(state))}:
            self.env["camera_photo"] = dict(list(want.items())[:16])
            self.row("browser", "capabilities.camera_photo", photos, self.env["camera_photo"], key="camera_photo",
                     reason=CAMERA_PHOTO_REASON)  # fmt: skip
        if (mime := media_types_view(v("media_type_answers"))) is not None:  # MIME types hash
            if containers := media_containers_of(v("media_type_answers")):
                self.env["media_containers"] = containers
                self.row("browser", "capabilities.media_type_answers", mime, mime, key="media_containers",
                         reason=MEDIA_TYPES_REASON)  # fmt: skip
            else:
                self.row("browser", "capabilities.media_type_answers", mime, mime, key="codecs_deny",
                         reason=MEDIA_TYPES_REASON)  # fmt: skip
        # voices: the device's list in its order
        voices = voices_view(v("speech_voices"))
        missing = NOT_CAPTURED_SC5
        # only Google's network voices on a Mac or Windows PC, which have their own: Chrome listed the OS's later and
        # the capture page took the list too early, so it is taken as not captured. The current page waits for them:
        # a Windows that still lists none has none (a server's or a cut-down system), a Mac always has some
        early = {"macos"} | ({"windows"} if self._collector("capabilities") < (1, 13, 1) else set())
        if voices and chrome_ranges.target_os(env) in early and all(x["local"] is False for x in voices):
            missing = VOICES_TRUNCATED.format(n=len(voices))
            voices = None
        if voices is not None:
            first = next((x for x in v("speech_voices") if isinstance(x, dict) and x.get("default")), None)
            why = VOICES_REASON
            if voices and first is not None and first.get("name") != voices[0]["name"]:
                why += "; the device's default is not its first voice (Chrome makes the first the default)"
            if (browser := self.cfg.browser).locale and browser.locale != self.val("browser", "locale"):
                voices = exit_locale.system_voices(
                    voices, browser.locale, browser.languages, chrome_ranges.target_os(env)
                )
                why += f"; named and ordered as on that system in the profile's language {browser.locale}"
            self.setenv("browser", "capabilities.speech_voices", "speech_voices", v("speech_voices"), voices, why)
        elif (cv := emulation.speech_voices(env)) is not None:
            why = f"{VOICES_REASON}; {missing}: " + VOICES_CLASS.get(chrome_ranges.target_os(env) or "", "")
            want_v = [x.model_dump() for x in cv]
            self.row("browser", "capabilities.speech_voices", None, want_v, key="speech_voices_class", reason=why)
        else:
            self.row(
                "browser",
                "capabilities.speech_voices",
                None,
                plan="NOT_REQUESTED",
                reason=f"{missing}; {VOICES_HOST_HIDDEN}",
            )
        self.row("browser", "capabilities.speech_recognition", None, "no-speech", plan="INFO", reason=RECOGNITION_INFO)
        # WebAuthn: the device's answers, its hybrid radio from its capabilities
        w = webauthn_view(v("webauthn"))
        if w is not None:
            caps = w["capabilities"] if isinstance(w["capabilities"], dict) else None
            hybrid = caps.get("hybridTransport") if caps else None
            radio = hybrid if isinstance(hybrid, bool) else emulation.webauthn(env).hybrid
            doc = {
                "uvpaa": w["uvpaa"],
                "conditional": w["conditional"] is not False,
                "hybrid": radio,
                "capabilities": caps,
            }
            if err := env_error("webauthn", doc):
                self.row(
                    "browser", "capabilities.webauthn", w, plan="UNSUPPORTED", reason=f"LDS cannot apply it: {err}"
                )
            else:
                self.env["webauthn"] = doc
                want_w = {"uvpaa": doc["uvpaa"], "conditional": doc["conditional"], "capabilities": caps}
                self.row("browser", "capabilities.webauthn", w, want_w, key="webauthn", reason=WEBAUTHN_REASON)
        else:
            cw = emulation.webauthn(env)
            want_w = {"uvpaa": cw.uvpaa, "conditional": cw.conditional, "capabilities": None}
            self.row("browser", "capabilities.webauthn", None, want_w, key="webauthn_class",
                     reason=WEBAUTHN_REASON + "; " + NOT_CAPTURED_SC5 + ": the platform's")  # fmt: skip

    def _platform(self) -> None:
        """patch 0049: the device's codecs and media answers, EME, system colors, scrollbars,
        editing behaviour, window.chrome, barcode formats, WebXR modes, heap memory, ICU data and wheel, from the
        capture (collector 1.5.0) or its class; each row requests what the session's own capture will show."""

        def v(name: str) -> Any:
            return self.val("capabilities", name)

        env = self.presented().model_copy(update={k: self.env[k] for k in ("device_memory",) if k in self.env})
        if isinstance(gpu_name := self.val("gpu", "webgl.unmasked_renderer"), str) and gpu_name:
            # the class's media answers follow the device's GPU (AV1 in hardware: emulation.AV1_GPU)
            env = env.model_copy(update={"webgl_identity": WebGLIdentity(mode="device", unmasked_renderer=gpu_name)})
        feats = set(self.host.features)
        built = build_codecs(feats)
        # codecs: deny those the device lacks; those this build cannot decode stay unsupported
        deny: set[str] = set()
        maps = {n: v(n) for n in ("video_codecs", "audio_codecs")}
        mc = media_caps_view(v("media_caps"))
        for m in maps.values():
            by: dict[str, list[bool]] = {}
            for t, ok in (m or {}).items():
                if isinstance(ok, bool) and (c := codec_of(t)):
                    by.setdefault(c, []).append(ok)
            deny |= {c for c, oks in by.items() if c in built and not any(oks)}
        deny |= {c for c, x in (mc or {}).items() if c in built and x is not None and not x["supported"]}
        if deny:
            self.env["codecs_deny"] = sorted(deny)
        for name, m in maps.items():
            parameter = f"capabilities.{name}"
            if not isinstance(m, dict) or not m:
                self.row("browser", parameter, None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
                continue
            want = {t: codec_of(t) in built and codec_of(t) not in deny for t in m}
            lack = sorted(t for t, ok in m.items() if ok is True and not want[t])
            why = CODECS_REASON
            if differ := sorted(t for t in m if m[t] is not want[t] and t not in lack):
                why += f"; the device differs in {', '.join(differ)} (a codec it has in one container, not another)"
            self.row("browser", parameter, m, want, key="codecs_deny", reason=why)
            if lack:
                self.row("browser", f"{parameter}.missing_on_host", dict.fromkeys(lack, True), plan="UNSUPPORTED",
                         reason=NO_DECODER.format(types=", ".join(lack)), alternative=ON_DEVICE)  # fmt: skip
        if "media_grid" in feats and (grid := media_grid(v("media_grid"))):
            self.env["media_grid"] = grid
            if "hardware_video" in feats and (records := hardware_video(v("video_encoder"))):
                self.env["hardware_video"] = records
        # WebRTC's video codecs lowered to the device's (patch 0087); the compared row stays (compared())
        if (wc := webrtc_video_codecs(v("webrtc_codecs"))) is not None and "webrtc_codecs" in feats:
            self.env["webrtc_codecs"] = wc
        # MediaCapabilities and WebCodecs hardware answers
        if mc is not None:
            caps = {c: {k: x[k] for k in ("smooth", "power_efficient", "hardware")}
                    for c, x in mc.items() if x is not None and x["supported"] and c in built}  # fmt: skip
            if caps:
                self.env["media_caps"] = caps
            want_mc = predicted_media_caps(mc, caps, deny, built)
            self.row("browser", "capabilities.media_caps", mc, want_mc, key="media_caps", reason=MEDIA_CAPS_REASON)
        elif (cls := emulation.media_caps(env)) is not None:
            caps = {c: x.model_dump() for c, x in cls.items()}
            self.env["media_caps"] = caps  # the flag from the device's GPU, as the row, not the session's WebGL
            want = predicted_media_caps(("h264", "hevc", "vp8", "vp9", "av1"), caps, deny, built)
            self.row("browser", "capabilities.media_caps", None, want, key="media_caps_class",
                     reason=f"{MEDIA_CAPS_REASON}; {NOT_CAPTURED_SC8}: the class's hardware decoders")  # fmt: skip
        else:
            self.row("browser", "capabilities.media_caps", None, plan="NOT_REQUESTED", reason=NOT_CAPTURED_SC8)
        # EME: protected content blocked (the default); a device that had Widevine gets an INFO row
        e = v("eme")
        want_e = {k: None for k in (e if isinstance(e, dict) else EME_KEYS)} | {"org.w3.clearkey": [""]}
        wv = e.get("com.widevine.alpha") if isinstance(e, dict) else None
        if isinstance(wv, list) and wv:
            why = EME_BLOCKED + EME_DEVICE_HAD.format(levels=", ".join(map(str, wv)))
            self.row("browser", "capabilities.eme", e, want_e, plan="INFO", alternative=EME_ALLOW_ALT, reason=why)
        else:
            why = EME_BLOCKED if isinstance(e, dict) else f"{EME_BLOCKED}; the device's own not captured"
            self.row("browser", "capabilities.eme", e if isinstance(e, dict) else None, want_e, key="enable_widevine",
                     reason=why)  # fmt: skip
        # CSS system colors
        sc = v("system_colors")
        if isinstance(sc, dict) and any(sc.values()):
            self.setenv("browser", "capabilities.system_colors", "system_colors", sc, sc, SYSTEM_COLORS_REASON)
        else:
            self.row("browser", "capabilities.system_colors", None, plan="NOT_REQUESTED",
                     reason=f"{NOT_CAPTURED_SC8}: this build's own colors (Chromium's defaults)")  # fmt: skip
        # scrollbars: overlay (no room) or classic
        bar = v("scrollbar")
        if isinstance(bar, int | float) and not isinstance(bar, bool):
            overlay = bar == 0
            if not env.mobile:
                self.env["scrollbars"] = "overlay" if overlay else "classic"
            why = SCROLLBAR_REASON + ("" if overlay or bar == 15 else SCROLLBAR_WIDTH.format(seen=f"{bar:g}"))
            self.row("browser", "capabilities.scrollbar", bar, 0 if overlay or env.mobile else 15, key="scrollbars",
                     reason=why)  # fmt: skip
        else:
            want_bar = 0 if env.mobile or emulation.scrollbars(env) == "overlay" else 15
            self.row("browser", "capabilities.scrollbar", None, want_bar, key="scrollbars_class",
                     reason=f"{SCROLLBAR_REASON}; {NOT_CAPTURED_SC8}: the class's")  # fmt: skip
        # editing behaviour, window.chrome: the presented platform's
        behaviour = emulation.editing(env) or "unix"
        ed = v("editing")
        want_ed = EDITING_PROBE[behaviour]
        why = EDITING_REASON if isinstance(ed, dict) else f"{EDITING_REASON}; {NOT_CAPTURED_SC8}"
        if isinstance(ed, dict) and ed != want_ed:
            why += "; the device's editing differs from its platform's (another browser engine or setting)"
        self.row("browser", "capabilities.editing", ed, want_ed, key="editing", reason=why)
        chrome = v("window_chrome")
        android = emulation.android(env) and "window_chrome" in feats and emulation.api_platform(env) == "android"
        if android and isinstance(chrome, list) and "app" in chrome and "chrome_app" in feats:
            self.env["chrome_app"], android = True, False
        want_c = ["loadTimes", "csi"] if android else ["loadTimes", "csi", "app"]
        why = CHROME_REASON if isinstance(chrome, list) else f"{CHROME_REASON}; {NOT_CAPTURED_SC8}"
        self.row("browser", "capabilities.window_chrome", chrome, want_c, key="window_chrome", reason=why)
        # permissions policy: what the browser itself allows no page (patch 0199), without what the page's header denied
        surface = self.val("browser", "engine_surface")
        denied = surface.get("policy_denied") if isinstance(surface, dict) else None
        if isinstance(denied, list) and "policy_denied" in feats:
            own = sorted({f for f in denied if isinstance(f, str)} - PAGE_DENIED)
            if own and env_error("policy_denied", own) is None:
                self.env["policy_denied"] = own
        # BarcodeDetector's formats and WebXR's modes
        bf = v("barcode_formats")
        barcodes = BARCODE_REASON if "barcode_decoder" in feats else NO_BARCODE_DECODER
        if isinstance(bf, list) and (bf or "barcode_none" in feats):
            self.setenv("browser", "capabilities.barcode_formats", "barcode_formats", bf, bf, barcodes)
        elif (cls_b := emulation.barcode_formats(env)) is not None:
            self.row("browser", "capabilities.barcode_formats", bf, cls_b, key="barcode_formats_class",
                     reason=f"{barcodes}; {NOT_CAPTURED_SC8}: the platform's detector")  # fmt: skip
        xr = v("xr")
        immersive = ("immersive-vr", "immersive-ar")
        if isinstance(xr, dict):
            modes = [m for m in immersive if xr.get(m) is True]
            self.env["xr_modes"] = modes
            want_x = {"inline": True} | {m: m in modes for m in immersive}
            self.row("browser", "capabilities.xr", xr, want_x, key="xr_modes", reason=XR_REASON)
        else:
            modes = emulation.xr_modes(env) or []
            want_x = {"inline": True} | {m: m in modes for m in immersive}
            self.row("browser", "capabilities.xr", None, want_x, key="xr_modes_class",
                     reason=f"{XR_REASON}; {NOT_CAPTURED_SC8}: the class's")  # fmt: skip
        # V8's heap limit from the device's memory, Intl's data
        heap = v("js_heap")
        if isinstance(heap, int | float) and not isinstance(heap, bool) and emulation.physical_memory(env):
            self.env["physical_memory"] = emulation.memory_for_heap(heap, emulation.android(env))  # not deviceMemory's
            self.row("browser", "capabilities.js_heap", heap, heap, key="physical_memory", reason=HEAP_REASON)
        else:
            why = HEAP_REASON + ("" if heap is not None else f"; {NOT_CAPTURED_SC8}")
            self.row("browser", "capabilities.js_heap", heap, plan="NOT_REQUESTED", reason=why)
        icu = v("intl")
        # A desktop site still uses the Android browser's ICU locale data.
        capabilities = self.docs.get("capabilities")
        android = emulation.android(env) or (capabilities is not None and android_desktop(capabilities))
        edge = (
            self.val("browser", "family") == "edge"
            and self.val("browser", "engine") == "blink"
            and not (android or env.mobile)
        )
        if android:
            self.env["icu_data"] = "android"
        elif edge and "icu_edge" in feats:
            self.env["icu_data"] = "edge"
        if not isinstance(icu, dict):
            self.row("browser", "capabilities.intl", None, plan="NOT_REQUESTED", reason=NOT_CAPTURED_SC8)
        elif edge and "icu_edge" not in feats:
            self.row(
                "browser",
                "capabilities.intl",
                icu,
                icu,
                plan="UNSUPPORTED",
                reason="This build lacks the Edge desktop ICU data set (icu_edge). Its default ICU omits "
                "Cherokee and Quechua calendars and Cherokee, Konkani and Lao collation.",
                alternative="use a build with the extended desktop ICU data set",
            )
        else:
            why = "Edge desktop locale coverage from this build's ICU sources (patch 0049)" if edge else ICU_REASON
            self.row("browser", "capabilities.intl", icu, icu, key="icu_data", reason=why)
        # the wheel: one notch the person scrolled during the capture
        w = v("wheel")
        d = w.get("delta_y") if isinstance(w, dict) else None
        notched = isinstance(w, dict) and w.get("delta_mode") == 0 and w.get("wheel_delta_y") == 120
        # a whole number of pixels only: a Mac's 4.000244140625 is one accelerated notch (patch 0052's model)
        if notched and isinstance(d, int | float) and 1 <= d <= 1000 and float(d).is_integer():
            self.env["wheel_delta"] = int(d)
        notch = self.env.get("wheel_delta") or emulation.wheel_delta(env)
        self.row("browser", "capabilities.wheel", w, notch, plan="INFO", reason=WHEEL_INFO)

    def webgl(self) -> None:
        from lds.runtime.webkit import SAFARI_GPU

        w = self.cfg.webgl
        # a WebKit session's caps are LDS WebKit patch 0018's (the library's feature), a Chromium one's patch 0005's
        patched = "webgl_caps" in (self.host.webkit_features if self.webkit_session else self.host.features)
        no_patch, alt = (NO_WEBKIT_PATCH, WEBKIT_PATCH_ALT) if self.webkit_session else (NO_PATCH, PATCH_ALT)
        available = self.val("gpu", "webgl.available")
        backend = w.backend if w.backend != "auto" else "disabled" if available is False else "auto"
        if backend == "auto":
            seen = self._backend()
        else:
            why = ""
            if backend == "gpu" and self.webkit_session and not self._host_gpu():
                # the port's stock backend without a GPU is Mesa's software GL under Safari's strings, not a GPU's
                backend, why = "swiftshader", f"GPU rendering gpu: {NO_GPU_HERE}, so WebKit draws on SwiftShader"
                self.issues.add("warning", "logic", "webgl_no_gpu", f"{why} (software rendering), as with auto",
                                "GPU rendering auto", None, "configuration_settings.webgl.backend")  # fmt: skip
            self.setenv("webgl", "gpu.backend", "webgl", self.val("gpu", "backend"), backend, reason=why)
            seen = gpu.swiftshader_caps() if backend == "swiftshader" and self._host_gpu() else self.host.webgl_host
        if self._software():  # SwiftShader as the device's class: its raised limits, highp where the class has it
            seen = self._swiftshader(seen)
        elif self.foreign_host and backend != "disabled" and self._host_gpu():
            self.issues.add("warning", "logic", "host_gpu_rendering", f"WebGL renders on this {self.host.host_os} "
                            f"host's GPU: its pixels (readPixels, canvas exports) are that GPU's, not a "
                            f"{self.platform or 'unknown'} device's", "GPU rendering SwiftShader draws as the device's "
                            "class on every host", None, "configuration_settings.webgl.backend")  # fmt: skip
        if backend != "disabled" and not self._software():
            self._vendor_warning()
        self._webgpu()
        self._gpu_identity()
        self.compared("webgl")
        if backend == "disabled":
            return
        snap2 = self.val("gpu", "webgl2.available")
        webgl2 = w.webgl2 if w.webgl2 is not None else snap2 is not False
        caps: dict[str, Any] = {"webgl2": webgl2}
        if webgl2:
            self.row(
                "webgl",
                "gpu.webgl2.available",
                snap2,
                True,
                plan="INFO",
                reason="WebGL2 depends on the host GPU; LDS can only turn it off",
            )
        elif patched:
            self.row("webgl", "gpu.webgl2.available", snap2, False, key="webgl_caps")
        else:
            self.row(
                "webgl",
                "gpu.webgl2.available",
                snap2,
                False,
                plan="UNSUPPORTED",
                reason="stock --disable-webgl2 turns WebGL2 off for <canvas> only; OffscreenCanvas and workers "
                f"keep it ({no_patch})"
                if not self.webkit_session
                else f"WebKitGTK has WebGL2 on every canvas ({no_patch})",
                alternative=alt,
            )
        for ctx in ("webgl", "webgl2") if webgl2 else ("webgl",):
            ext = self.val("gpu", f"{ctx}.extensions")
            if isinstance(ext, list) and not all(isinstance(x, str) for x in ext):
                ext = None  # malformed names: the snapshot's validation reports them
            if w.extensions == "host" or not isinstance(ext, list):
                why = "host extensions kept (profile setting)" if w.extensions == "host" else "not captured"
                self.row("webgl", f"gpu.{ctx}.extensions", ext, plan="NOT_REQUESTED", reason=why)
            elif not patched:
                self.row("webgl", f"gpu.{ctx}.extensions", ext, plan="UNSUPPORTED", reason=no_patch, alternative=alt)
            else:
                host_ext = None if self.webkit_session else (seen or {}).get(f"{ctx}.extensions")
                missing = sorted(set(ext) - set(host_ext)) if isinstance(host_ext, list) else []
                # the ones the host has: those missing on it cannot appear either way and get their own row below
                allowed = sorted(set(ext) - set(missing))
                renderer = (self.env.get("webgl_identity") or {}).get("unmasked_renderer")
                if self.webkit_session and renderer == SAFARI_GPU["unmasked_renderer"]:
                    renderer = None  # WebKit's own string: no LDS_WEBGL_UNMASKED_RENDERER, so 0005 keeps the extension
                if (
                    "WEBGL_debug_shaders" in allowed
                    and renderer
                    and (self.webkit_session or not self._shaders(renderer))
                ):
                    allowed.remove("WEBGL_debug_shaders")
                    lang = gpu.shader_language(renderer)
                    self.row(
                        "webgl",
                        f"gpu.{ctx}.extensions.hidden_by_identity",
                        ["WEBGL_debug_shaders"],
                        plan="UNSUPPORTED",
                        reason="GPU identity 'device' does not offer it: "
                        + (
                            "this Chromium build lacks LDS patch 0026 (feature angle_shader_output), which translates "
                            f"shaders to the device's {lang}"
                            if lang in gpu.TRANSLATED
                            else "a translated shader would name the host's GPU backend"
                        ),
                        alternative=BUILD_ALT if lang in gpu.TRANSLATED else ON_DEVICE,
                    )
                caps["ext1" if ctx == "webgl" else "ext2"] = allowed
                self.row(
                    "webgl",
                    f"gpu.{ctx}.extensions",
                    ext,
                    allowed,
                    key="webgl_caps",
                    reason="allow-list: extensions outside it are unavailable"
                    + (gained_why(allowed) if self._software() else "")
                    + (f"; {len(missing)} the host lacks are left out" if missing else ""),
                )
                if missing:
                    self.row(
                        "webgl",
                        f"gpu.{ctx}.extensions.missing_on_host",
                        missing,
                        plan="UNSUPPORTED",
                        reason=missing_why(missing, self._software(), self.host.features),
                        alternative=ON_DEVICE,
                    )
        if self.webkit_session:
            self._webkit_limits(caps, webgl2, patched)
        else:
            self._limits(caps, webgl2, patched, seen)
            self._precision(caps, webgl2, patched, seen)
            self._computed_precision()
            self._samples(caps, webgl2, patched, seen)
            self._msaa_levels(webgl2, seen)
            self._max_contexts()
            self._translated_shader(webgl2)
            self._render(webgl2)
        if len(caps) > 1 or not webgl2:  # something to restrict
            try:
                self.env["webgl_caps"] = WebGLCaps.model_validate(caps).model_dump(mode="json")
            except ValidationError as e:  # nothing of it is applied: no row may claim otherwise
                for row, key in self.rows:
                    if key == "webgl_caps":
                        row.plan, row.reason = "UNSUPPORTED", f"refused: {e.errors()[0]['msg']}"

    def _webgpu_where(self) -> str:
        """Where the session's WebGPU adapter comes from: "software" (SwiftShader's Vulkan adapter at Chromium's safe
        level, patch 0028; on WebKit Dawn's Vulkan CPU adapter, WEBKIT_WEBGPU), "host" (this host's own), or why it has
        none."""
        if self.webkit_session and "webgpu" not in self.host.webkit_features:
            return NO_DAWN
        if self.env.get("webgpu") == "disabled":
            return "WebGPU is off for this profile"
        if self.webkit_session:
            return "software"
        if self._software():
            if "webgpu_software" in self.host.features:
                return "software"
            return "Chromium offers no WebGPU adapter where WebGL renders on SwiftShader; " + (
                "an LDS build with patch 0028 (feature webgpu_software) runs WebGPU on SwiftShader"
            )
        if (self.host.webgl_host or {}).get("gpu.hardware") is False:  # WebGL off on a host without a GPU
            return "no GPU renders here and WebGL is off: SwiftShader's WebGPU adapter comes with WebGL on SwiftShader"
        if (self.host.webgl_host or {}).get("webgpu.available") is False:
            return "this host's GPU offers no WebGPU adapter"
        return "host"

    def _webgpu(self) -> None:
        """WebGPU as on the device: off where the device had no adapter; on a host without a GPU,
        SwiftShader's Vulkan adapter at Chromium's safe level (patch 0028); the device's features (an allow-list),
        limits (lowered in Dawn), preferred canvas format and subgroup sizes planned against what that adapter shows."""
        avail = self.val("gpu", "webgpu.available")
        if avail is False:
            self.env["webgpu"] = "disabled"
            why = "WebGPU off (Chromium feature WebGPUService): navigator.gpu stays, requestAdapter() resolves null"
            self.row("webgl", "gpu.webgpu", avail, False, key="webgpu", reason=why)
            return
        where = self._webgpu_where()
        if avail is None:
            self.row("webgl", "gpu.webgpu", avail, plan="NOT_REQUESTED", reason="not captured on the device")
            return
        if where not in ("software", "host"):
            alt = BUILD_ALT if "patch 0028" in where else ON_DEVICE
            self.row("webgl", "gpu.webgpu", avail, plan="UNSUPPORTED", reason=where, alternative=alt)
            return
        if self.webkit_session:
            self.row("webgl", "gpu.webgpu", avail, True, key="webgpu", reason=WEBKIT_WEBGPU)
        elif where == "software":
            why = "SwiftShader's Vulkan adapter at Chromium's safe level (patch 0028, --lds-webgpu-software, stock "
            why += "--use-webgpu-adapter=swiftshader): no unsafe features, the blocklist and timestamp quantization "
            why += "stay; compute and rendering run in software"
            self.row("webgl", "gpu.webgpu", avail, True, key="webgpu", reason=why)
        else:  # nothing to apply: the host's own adapter is there, as on the device
            why = "this host's own WebGPU adapter: LDS changes nothing"
            self.row("webgl", "gpu.webgpu", avail, True, plan="INFO", reason=why)
        if "webgpu_caps" not in (self.host.webkit_features if self.webkit_session else self.host.features):
            no_caps, alt = (NO_WEBGPU_CAPS, BUILD_ALT)
            if self.webkit_session:
                no_caps, alt = NO_WEBKIT_WEBGPU_CAPS, WEBKIT_WEBGPU_ALT
            for name in ("features", "limits"):
                p = f"gpu.webgpu.{name}"
                self.row("webgl", p, self.val("gpu", f"webgpu.{name}"), plan="UNSUPPORTED", reason=no_caps,
                         alternative=alt)  # fmt: skip
            return
        # no table of Dawn's software adapter on WebKit: planned as the device's, the report names what it lacks
        seen: dict[str, Any] = {}
        if not self.webkit_session:
            seen = gpu.swiftshader_webgpu(self.host.features) if where == "software" else (self.host.webgl_host or {})
        caps: dict[str, Any] = {}
        self._webgpu_features(caps, seen, where)
        self._webgpu_limits(caps, seen, where)
        self._webgpu_canvas_format(caps)
        self._webgpu_subgroups(caps, seen, where)
        if caps:
            try:
                self.env["webgpu_caps"] = WebGPUCaps.model_validate(caps).model_dump(mode="json", exclude_none=True)
            except ValidationError as e:  # nothing of it is applied: no row may claim otherwise
                for row, key in self.rows:
                    if key == "webgpu_caps":
                        row.plan, row.reason = "UNSUPPORTED", f"refused: {e.errors()[0]['msg']}"

    def _webgpu_features(self, caps: dict[str, Any], seen: dict[str, Any], where: str) -> None:
        """GPUAdapter.features as on the device: an allow-list the GPU process applies (patch 0028), requestDevice
        refuses the rest; what the adapter lacks, or Chromium does not know, stays unavailable with the reason."""
        p, feats = "gpu.webgpu.features", self.val("gpu", "webgpu.features")
        if not isinstance(feats, list) or not all(isinstance(x, str) for x in feats):
            self.row("webgl", p, feats, plan="NOT_REQUESTED", reason="not captured on the device")
            return
        if self.cfg.webgl.extensions == "host":
            self.row("webgl", p, feats, plan="NOT_REQUESTED", reason="host features kept (profile setting)")
            return
        # a WebKit device's names are WebKit's own (Safari's float16-renderable too)
        known = set(feats) if self.webkit_session else set(gpu.table()["blink_webgpu_features"])
        foreign = sorted(set(feats) - known)
        own = seen.get("webgpu.features")
        missing = sorted(set(feats) & known - set(own)) if isinstance(own, list) else []
        allowed = sorted(set(feats) & known - set(missing))
        caps["features"] = allowed
        why = "allow-list (patch 0028): the adapter's features outside it are unavailable, requestDevice refuses them"
        gained = sorted(set(allowed) & set(gpu.ext_webgpu_features(self.host.features)))
        if where == "software" and gained:
            nums = sorted({EXT_WEBGPU_PATCH.get(n, "0025") for n in gained})
            why += f"; {', '.join(gained)}: SwiftShader's own (patch{'es' * (len(nums) > 1)} {', '.join(nums)}, "
            why += "--lds-swiftshader=ext)" + (f"; {F16_ROUNDED}" if "shader-f16" in gained else "")
        if missing or foreign:
            why += f"; {len(missing) + len(foreign)} of the device's are left out"
        self.row("webgl", p, feats, allowed, key="webgpu_caps", reason=why)
        if missing:
            why = webgpu_missing_why(missing, where, self.host.features)
            self.row("webgl", f"{p}.missing_on_host", missing, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
        if foreign:
            self.row("webgl", f"{p}.not_chromium", foreign, plan="UNSUPPORTED", reason=WEBGPU_FOREIGN,
                     alternative=ON_DEVICE)  # fmt: skip

    def _webgpu_limits(self, caps: dict[str, Any], seen: dict[str, Any], where: str) -> None:
        """Every captured limit at or below this adapter's and not worse than WebGPU's default: Dawn lowers it
        (patch 0028), GPUAdapter.limits reports it and requestDevice refuses more."""
        lim = self.val("gpu", "webgpu.limits")
        if not isinstance(lim, dict) or not lim:
            self.row("webgl", "gpu.webgpu.limits", lim, plan="NOT_REQUESTED", reason="not captured on the device")
            return
        if self.cfg.webgl.limits == "host":
            self.row("webgl", "gpu.webgpu.limits", lim, plan="NOT_REQUESTED", reason="host limits kept")
            return
        own = seen.get("webgpu.limits")
        own = own if isinstance(own, dict) else {}
        stock = gpu.table()["swiftshader_webgpu"]["webgpu.limits"]
        out: dict[str, int] = {}
        webkit = self.webkit_session
        for name, target in sorted(lim.items()):
            p, spec, hv = f"gpu.webgpu.limits.{name}", WEBGPU_LIMITS.get(name), own.get(name)
            if webkit and name == "maxImmediateSize":
                spec = None  # no limit of WebKit's GPUSupportedLimits
            if spec is None or not isinstance(target, int) or isinstance(target, bool):
                why = "not a WebGPU limit of this Chromium (another engine's or a newer one's)"
                if webkit:
                    why = "not a WebGPU limit LDS_WEBGPU_LIMITS sets (LDS WebKit patch 0068: WebGPU's 31 standard ones)"
                self.row("webgl", p, target, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
                continue
            kind, default = spec
            best = WEBGPU_CHROME_TOP[name]
            follow = WEBKIT_WEBGPU_FOLLOW.get(name) if webkit else None

            def better(a: int, b: int, kind: str = kind) -> bool:
                return a > b if kind == "max" else a < b

            if better(default, target) or (kind == "align" and target & (target - 1)):
                why = f"worse than WebGPU's default {default}: no conforming adapter reports it"
                self.row("webgl", p, target, plan="UNSUPPORTED", reason=why)
            elif follow and lim.get(follow) != target:
                why = f"follows {follow} in WebKit ({lim.get(follow)} on the device); LDS_WEBGPU_LIMITS lacks its name"
                self.row("webgl", p, target, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
            elif webkit:  # Dawn's software adapter: what it lacks, the session report names (no table of it here)
                out[name] = target
                self.row("webgl", p, target, target, key="webgpu_caps", reason="lowered in Dawn (patch 0068)")
            elif better(target, best):
                why = f"Chromium reports at most {best} on any adapter (Dawn's top tier): another engine's value"
                self.row("webgl", p, target, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
            elif isinstance(hv, int) and better(target, hv):
                why = f"this adapter allows {'at most' if kind == 'max' else 'at least'} {hv}"
                if where == "software":
                    why += "; " + WEBGPU_ABOVE_SOFTWARE.get(name, "SwiftShader's, also with its raised limits")
                self.row("webgl", p, target, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
            else:
                out[name] = target
                why = "lowered in Dawn (patch 0028): reported and enforced (requestDevice refuses more)"
                s = stock.get(name)
                if where == "software" and isinstance(s, int) and better(target, s):
                    if name in WEBGPU_ABOVE_SOFTWARE:
                        why += ". Allocations above 1 GiB fail with an out-of-memory error (0183)"
                    else:
                        why += f"; better than SwiftShader's stock {s}: its raised limits (patches 0023, 0029)"
                self.row("webgl", p, target, target, key="webgpu_caps", reason=why)
        caps["limits"] = out

    def _webgpu_canvas_format(self, caps: dict[str, Any]) -> None:
        """getPreferredCanvasFormat() as on the device (patch 0028; collector 1.6.0). Without a capture: Chromium's
        compile-time choice for the device's platform (rgba8unorm on Android and Linux, bgra8unorm elsewhere; Safari's
        is bgra8unorm everywhere)."""
        p, got = "gpu.webgpu.canvas_format", self.val("gpu", "webgpu.canvas_format")
        doc = self.docs.get("platform")
        os = os_name(doc) if doc else None
        if isinstance(got, str) and got not in ("bgra8unorm", "rgba8unorm"):
            why = f"{got}: not a format a browser prefers for a canvas (bgra8unorm, rgba8unorm)"
            self.row("webgl", p, got, plan="UNSUPPORTED", reason=why)
            return
        if got is None and os is None:
            self.row("webgl", p, None, plan="NOT_REQUESTED", reason=NOT_CAPTURED_WEBGPU)
            return
        if self.webkit_session and got not in (None, "bgra8unorm"):  # WebKit's own, no parameter (patch 0068)
            why = "WebKit's getPreferredCanvasFormat() is bgra8unorm on every port, as Safari's: LDS passes none"
            self.row("webgl", p, got, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
            return
        fmt = got or ("rgba8unorm" if os in ("android", "linux", "chromeos") else "bgra8unorm")
        fmt = "bgra8unorm" if self.webkit_session else fmt
        caps["canvas_format"] = fmt
        why = "the device's (patch 0028)"
        if not got:
            why = f"Chromium's for the device's platform ({os}), fixed when it is built (patch 0028); "
            why += NOT_CAPTURED_WEBGPU
        self.row("webgl", p, got, fmt, key="webgpu_caps", reason=why)

    def _webgpu_subgroups(self, caps: dict[str, Any], seen: dict[str, Any], where: str) -> None:
        """Use measured sizes on hardware, select an execution width on software."""
        adapter = self.val("gpu", "webgpu.adapter")
        sizes = gpu.subgroup_sizes(adapter)
        features = self.host.webkit_features if self.webkit_session else self.host.features
        configurable = where == "software" and "swiftshader_subgroups" in features
        p = "gpu.webgpu.subgroup_sizes"
        own = seen.get("webgpu.subgroup_sizes")  # SwiftShader's, or the host adapter's from the registration probe
        if configurable and (pair := gpu.subgroup_sizes(adapter, defaults=True)):
            if pair[0] > pair[1] or any(n not in (4, 8, 16, 32, 64, 128) for n in pair):
                self.row("webgl", p, sizes, plan="UNSUPPORTED", reason="unsupported SwiftShader subgroup size range")
                return
            caps["subgroup_sizes"] = pair
            if self.webkit_session and not sizes:
                # Older Safari versions hide both GPUAdapterInfo members. The
                # execution width still applies to shaders that use subgroups.
                why = "SwiftShader uses the GPU default width. The capture has no subgroup sizes to compare."
                self.row("webgl", p, None, pair, plan="INFO", reason=why)
                return
            reason = "captured widths" if sizes else "default widths for this GPU architecture"
            self.row("webgl", p, sizes, pair, key="webgpu_caps", reason=f"SwiftShader executes the {reason} (0182)")
        elif not sizes:
            self.row("webgl", p, None, plan="NOT_REQUESTED", reason=NOT_CAPTURED_WEBGPU)
        elif sizes == own:
            who = "SwiftShader's" if where == "software" else "this host's adapter's"
            self.row("webgl", p, sizes, plan="INFO", reason=f"{who} subgroups are as wide as the device's")
        elif self.webkit_session:
            self.row("webgl", p, sizes, plan="UNSUPPORTED", reason=WEBKIT_SUBGROUPS, alternative=ON_DEVICE)
        elif where == "software":
            self.row("webgl", p, sizes, plan="UNSUPPORTED", reason=SUBGROUPS_SOFTWARE, alternative=ON_DEVICE)
        else:
            why = f"this host's adapter reports its own subgroup sizes ({own if own else 'not probed yet'})"
            self.row("webgl", p, sizes, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)

    def _host_gpu(self) -> bool:
        """This host renders WebGL on a GPU (the registration probe saw hardware WebGL)."""
        return (self.host.webgl_host or {}).get("gpu.hardware") is True

    def identity(self) -> str:
        """The GPU identity this session applies: auto is the device's strings, on a host GPU and on SwiftShader alike
        (SwiftShader's strings on a phone or a Mac read as an emulator or a server), masked when the
        snapshot has none, so a host GPU's strings never reach a page; a WebKit session's own are Safari's (Apple GPU)
        on any host."""
        mode = self.cfg.webgl.identity
        if mode != "auto":
            return mode
        captured = self.val("gpu", "webgl.unmasked_renderer") or self.val("gpu", "webgl.unmasked_vendor")
        return "device" if captured else "host" if self.webkit_session else "masked"

    def _identity_renderer(self) -> str | None:
        """The unmasked renderer the GPU identity reports. The caps are made before _gpu_identity sets it, so before
        then: device's is the snapshot's, masked's on a Mac profile the Apple bucket's (gpu.bucket_for)."""
        if "webgl_identity" in self.env:
            renderer = self.env["webgl_identity"].get("unmasked_renderer")
            return renderer if isinstance(renderer, str) else None
        mode = self.identity()
        if mode == "device":
            renderer = self.val("gpu", "webgl.unmasked_renderer")
            return renderer if isinstance(renderer, str) else None
        if mode == "masked" and self.val("platform", "os_family") in OS_BUCKETS:
            bucket, _, _ = self._masked_bucket()
            return bucket["strings"][1] if bucket else None
        return None

    def _masked_bucket(self) -> tuple[dict[str, Any] | None, str, str]:
        """(bucket, why there is none, its OS) masked takes, as the launch's gpu.resolve: the bucket follows the
        profile's OS, an Intel Mac's ("macos-x86": an x86 class) has none."""
        os_name = self.val("platform", "os_family")
        arch = self.env.get("raster_arch") or ("x64-ml3" if self.val("platform", "architecture") == "x86" else "")
        if os_name == "macos" and arch.startswith("x64"):
            os_name = "macos-x86"
        bucket, why = gpu.bucket_for(self._webgl(), self.host.webgl_host, os_name)
        return bucket, why, os_name

    def _vendor_warning(self) -> None:
        """host_gpu_vendor: the reported GPU is another vendor's than the one that renders here."""
        if pair := gpu.vendor_mismatch(self._identity_renderer(), self.host.webgl_host):
            self.issues.add("warning", "logic", "host_gpu_vendor", f"WebGL renders on this host's {pair[1]} GPU under "
                            f"a {pair[0]} GPU's identity: pixels, shader precision and {pair[1]}'s own extensions "
                            "are this GPU's", "GPU rendering SwiftShader draws as the device's class, or GPU identity "
                            "masked", None, "configuration_settings.webgl.backend")  # fmt: skip

    def _software(self) -> bool:
        """The session renders WebGL on SwiftShader (WebGL auto on a host without a GPU, or chosen)."""
        return self._webgl() == "swiftshader"

    def _webgl(self) -> str:
        """The backend the launch takes for env.webgl (gpu.webgl_backend): auto under another platform's profile,
        SwiftShader."""
        webgl = str(self.env.get("webgl", "gpu"))
        if webgl == "auto" and self.foreign_host:
            return "swiftshader"
        return gpu.webgl_backend(webgl, self.host.webgl_host)

    def _precision_class(self) -> str | None:
        """How the device's GPU computes mediump/lowp (precision_class)."""
        return precision_class(self.val("gpu", "webgl.computed_precision"), self.val("gpu", "webgl.precision"))

    def _swiftshader(self, seen: dict[str, Any] | None) -> dict[str, Any]:
        """What SwiftShader shows this profile: its raised limits (patch 0023; the launch turns them on when the
        device's limits are above its stock ones) and, for a highp-class device, mediump and lowp reported as highp
        (patch 0024); the extensions, sample counts and coverage of patch 0025 the launch turns on for the device."""
        ref = gpu.swiftshader_caps(self.host.features)
        out = {**ref, **(seen or {})}
        if "swiftshader_limits" in self.host.features:
            out |= {k: ref[k] for k in ("webgl.limits", "webgl2.limits", "webgl2.samples", "webgl2.msaa_levels")}
        for ctx in ("webgl.extensions", "webgl2.extensions"):  # what this host's session saw, with the modes' own
            if isinstance(out.get(ctx), list):
                out[ctx] = sorted({*out[ctx], *ref[ctx]})
                if gpu.pvrtc_decoded(self._identity_renderer(), self.host.features):  # patch 0081, Apple identity
                    out[ctx] = sorted({*out[ctx], gpu.PVRTC})
        if self._precision_class() == "highp" and "angle_precision_highp" in self.host.features:
            p = dict(out.get("webgl.precision") or {})
            for shader in ("VERTEX_SHADER", "FRAGMENT_SHADER"):
                for kind in ("LOW", "MEDIUM"):
                    p[f"{shader}.{kind}_FLOAT"], p[f"{shader}.{kind}_INT"] = [127, 127, 23], [31, 30, 0]
            out["webgl.precision"] = p
        return out

    def _computed_precision(self) -> None:
        """mediump/lowp arithmetic as the device's GPU class: binary16 on SwiftShader for a mobile GPU,
        highp for desktop and Apple GPUs (patch 0024); the session measures it as the capture page does. A host GPU
        computes them at its own precision."""
        p, cls = "gpu.webgl.computed_precision", self._precision_class()
        source = self.val("gpu", "webgl.computed_precision")
        if cls is None:
            self.row("webgl", p, source, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        want = computed_bits(cls)
        if not self._software():
            base = self.host.webgl_host or {}
            host = precision_class(base.get("webgl.computed_precision"), base.get("webgl.precision"))
            if host == cls:
                why = f"this host's GPU computes mediump/lowp as the device's class does ({cls}, by its report)"
                self.row("webgl", p, source, want, plan="INFO", reason=why)
            else:
                why = f"this host's GPU computes mediump/lowp at its own precision ({host or 'not verified'}); "
                why += "SwiftShader computes the device's class (WebGL backend swiftshader)"
                self.row("webgl", p, source, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
            return
        feature = "swiftshader_fp16" if cls == "fp16" else "angle_precision_highp"
        if feature not in self.host.features:
            why = f"this Chromium build lacks LDS patch 0024 (feature {feature}): SwiftShader reports mediump/lowp "
            why += "as binary16 and computes them in fp32"
            self.row("webgl", p, source, plan="UNSUPPORTED", reason=why, alternative=BUILD_ALT)
            return
        self.env["shader_precision"] = cls
        why = (
            "mediump and lowp results rounded to binary16 on SwiftShader (patch 0024), as mobile GPUs compute them"
            if cls == "fp16"
            else "mediump and lowp computed and reported as highp on SwiftShader (patch 0024, stock "
            "enablePrecisionQualifiers off), as desktop and Apple GPUs compute them"
        )
        if source is None:
            why += f"; the class from getShaderPrecisionFormat, {NOT_CAPTURED}"
        if source is not None and source != want:  # an Apple GPU measures 32 bits, SwiftShader's fp32 23
            why += f"; the device measured {source}, which SwiftShader's arithmetic cannot show: the class's {want}"
            self.row("webgl", p, source, want, "UNSUPPORTED", reason=why, alternative=ON_DEVICE)
        else:
            self.row("webgl", p, source, want, key="shader_precision", reason=why)
        if cls == "fp16":
            self._gpu_canvas()

    def _gpu_canvas(self) -> None:
        """Chromium draws the 2D canvas on SwiftShader (Skia's GPU raster, its half types mediump), so
        with binary16 mediump the canvas is drawn at a mobile GPU's precision: its compared row says so. Only with the
        raster left to this host: a raster class draws the 2D canvas on the CPU."""
        if "raster" not in self.host_classes:
            return
        for i, (row, _) in enumerate(self.rows):
            if row.parameter == "render.canvas_geometry" and row.reason in (COMPARED_REASON, NOT_CAPTURED):
                why = GPU_CANVAS if row.reason == COMPARED_REASON else f"{GPU_CANVAS}; {NOT_CAPTURED}"
                self.rows[i] = (row.model_copy(update={"plan": "APPLY", "reason": why}), "shader_precision")

    def _backend(self) -> dict[str, Any] | None:
        """WebGL auto, the launch's one rule (gpu.webgl_backend; two modes): this host's GPU when the
        session's launch context has one (its probe saw hardware WebGL there) and the profile is of this host's
        platform, else SwiftShader as the device's class, the same on every host. What the host GPU lacks of the
        device's values shows in their own rows (UNSUPPORTED). Returns what the chosen renderer shows (the context's
        probe and verification, or the SwiftShader reference of gpu_buckets.json on a GPU host)."""
        base, src = self.host.webgl_host, self.val("gpu", "backend")
        self.env["webgl"] = "auto"
        if gpu.webgl_backend("auto", base) == "swiftshader":  # SwiftShader measured itself here
            why = f"{(base or {}).get('gpu.unusable') or NO_GPU_HERE}: SwiftShader (software rendering)"
            self.row("webgl", "gpu.backend", src, "swiftshader", key="webgl", reason=why)
            return base
        if self.foreign_host:  # the launch's auto decides the same by the profile's OS (gpu.backend_for)
            if not self.platform:  # no OS the launch could read: SwiftShader said outright
                self.env["webgl"] = "swiftshader"
            why = f"this {self.host.host_os} host's GPU is no {self.platform or 'unknown'} device's: SwiftShader "
            why += "(software rendering) draws as the device's class on every host"
            self.row("webgl", "gpu.backend", src, "swiftshader", key="webgl", reason=why)
            return gpu.swiftshader_caps()  # its reference (gpu_buckets.json)
        if not self._host_gpu():  # the registration probe has not run: Chromium's own choice
            why = "the host's own GPU stack renders WebGL (WebGL auto: SwiftShader on a host without one)"
            self.row("webgl", "gpu.backend", src, "auto", plan="INFO", reason=why)
            return base
        if self.webkit_session:  # no launch decides it again: LDS_WEBGL_SWIFTSHADER only off this host's GPU
            self.env["webgl"] = "gpu"
        renderer = (base or {}).get("gpu.unmasked_renderer") or "this host's GPU"
        why = f"this host's GPU ({renderer}) in the session's launch context, as a {self.host.host_os} device's"
        if "webgl.extensions" not in (base or {}):
            why += "; its WebGL values are not verified with this build yet (the GPU probe's page is not built)"
        elif lacks := shortfall(
            {k: self.val("gpu", k) for k in DEVICE_GL}, base, "webgl_caps_samples_one" in self.host.features
        ):
            why += f"; it lacks {_few(lacks)} of the device's (their rows)"
        self.row("webgl", "gpu.backend", src, "gpu", key="webgl", reason=why)
        return base

    def _gpu_identity(self) -> None:
        """GPU identity (patch 0006): host keeps the real strings; masked reports the generalised bucket of the
        profile's OS, a Linux profile's of this host's GPU (the launch applies it, gpu.resolve; a Linux profile
        without a bucket has WEBGL_debug_renderer_info removed, another OS's is refused), on WebKit Safari's own
        generalised strings; device reports the snapshot's unmasked strings and WebGPU adapter info."""
        from lds.runtime.webkit import SAFARI_GPU, SAFARI_WEBGPU

        mode = self.identity()
        os_family = self.val("platform", "os_family")  # the bucket follows the profile's platform
        bucket, no_bucket, bucket_os = self._masked_bucket()
        host = "this host's GPU, the same in every LDS profile"
        own = os_family in OS_BUCKETS
        generalised = "the {} bucket of " + (f"every {os_family} profile" if own else host)
        # the launch refuses masked without a bucket under another OS than this host's (gpu.foreign_without_bucket):
        # never this host's GPU strings nor WEBGL_debug_renderer_info removed, which no such device shows
        refused = mode == "masked" and bucket is None and bucket_os != self.host.host_os and not self.webkit_session
        refused = refused and no_bucket != gpu.NOT_CHECKED  # the probe runs before the first start: decided then
        if refused:
            auto = self.cfg.webgl.identity == "auto"  # the snapshot has no GPU strings
            code = "gpu_strings_missing" if auto else "webgl_identity_no_bucket"
            what = "auto falls back to masked (the device's snapshot has no GPU strings), which" if auto else "masked"
            self.issues.add("error", "logic", code, f"GPU strings: {what} has no {bucket_os} bucket here "
                            f"({no_bucket}); this {self.host.host_os} host's GPU strings would be no "
                            f"{self.platform or 'unknown'} device's", NO_GPU_STRINGS_HINT + "; or WebGL backend "
                            "swiftshader (the Windows bucket's)" * (bucket_os == "windows"), "gpu",
                            "configuration_settings.webgl.identity")  # fmt: skip
        if self.webkit_session:  # the buckets are Chromium's (ANGLE strings); WebKit's own are Safari's generalised
            bucket = {"label": "Safari", "strings": [SAFARI_GPU["unmasked_vendor"], SAFARI_GPU["unmasked_renderer"]]}
            generalised = "WebKit's own strings, as Safari reports on every Apple device"
            if "webgpu" in self.host.webkit_features:  # and its GPUAdapterInfo on Dawn's adapter (0068)
                bucket["webgpu"] = {k: v for k, v in SAFARI_WEBGPU.items() if k != "is_fallback"}
        same = "Chrome reports these alike on every device; the build's own are kept"
        for name in ("webgl.vendor", "webgl.renderer"):  # 'WebKit' / 'WebKit WebGL' in every mode
            self.row("webgl", f"gpu.{name}", self.val("gpu", name), plan="INFO", reason=same)
        ident: dict[str, Any] = {"mode": mode}
        for key in ("unmasked_vendor", "unmasked_renderer"):
            p, v = f"gpu.webgl.{key}", self.val("gpu", f"webgl.{key}")
            if refused:  # the plan is INVALID (webgl_identity_no_bucket, or auto's gpu_strings_missing)
                why = f"not applied: no {bucket_os} bucket here ({no_bucket})"
                self.row("webgl", p, v, plan="UNSUPPORTED", reason=why, alternative=NO_GPU_STRINGS_HINT)
            elif mode == "host":
                self.row("webgl", p, v, plan="UNSUPPORTED", reason=NO_GPU_STRINGS, alternative=IDENTITY_ALT)
            elif mode == "masked" and bucket:
                want = bucket["strings"][key == "unmasked_renderer"]
                why = f"generalised: {generalised.format(bucket['label'])}"
                self.row("webgl", p, v, want, key="webgl_identity", reason=why)
            elif mode == "masked" and no_bucket == gpu.NOT_CHECKED and bucket_os != self.host.host_os:
                why = f"the {bucket_os} bucket of the GPU the start checks ({no_bucket}); none fits: the start refuses"
                self.row("webgl", p, v, plan="INFO", reason=why)
            elif mode == "masked":
                why = f"WEBGL_debug_renderer_info is unavailable: no bucket ({no_bucket})"
                self.row("webgl", p, v, MASKED, key="webgl_identity", reason=why)
            elif v is None:
                self.row("webgl", p, v, plan="NOT_REQUESTED", reason="not captured on the device")
            else:
                ident[key] = v
                self.row("webgl", p, v, v, key="webgl_identity", reason=REPORTED_ONLY)
        adapter = self.val("gpu", "webgpu.adapter")
        info = {
            k: adapter[k]
            for k in ("vendor", "architecture", "device", "description")
            if isinstance(adapter, dict) and isinstance(adapter.get(k), str) and adapter[k]
        }
        where = self._webgpu_where()
        # SwiftShader's adapter reported as the identity's GPU (patch 0028): isFallbackAdapter false; WebKit's always
        caps = self.webkit_session or "webgpu_caps" in self.host.features
        soft = {"is_fallback": False} if where == "software" and caps else {}
        soft_why = "; SwiftShader's adapter reported as a GPU's: isFallbackAdapter false (patch 0028)" if soft else ""
        rest = "; features and limits: gpu.webgpu.features, gpu.webgpu.limits"
        if where not in ("software", "host") and mode == "device" and info:
            self.row("webgl", "gpu.webgpu.adapter", adapter, plan="UNSUPPORTED", reason=where, alternative=ON_DEVICE)
        elif mode == "device" and info:
            ident["webgpu"] = info
            reason = "reported adapter info" + (" (this host's own adapter)" if where == "host" else "") + rest
            self.row("webgl", "gpu.webgpu.adapter", adapter, {**info, **soft}, key="webgl_identity",
                     reason=reason + soft_why)  # fmt: skip
        elif mode == "device":
            self.row("webgl", "gpu.webgpu.adapter", adapter, plan="NOT_REQUESTED", reason="not captured on the device")
        elif refused:  # as the strings
            why = f"not applied: no {bucket_os} bucket here ({no_bucket})"
            self.row("webgl", "gpu.webgpu.adapter", adapter, plan="UNSUPPORTED", reason=why,
                     alternative=NO_GPU_STRINGS_HINT)  # fmt: skip
        elif mode == "masked" and where not in ("software", "host"):
            self.row("webgl", "gpu.webgpu.adapter", adapter, plan="INFO", reason=where)
        elif mode == "masked" and bucket and "webgpu" in bucket:  # WebKit's (Safari) has none: WebKitGTK no adapter
            why = f"the {bucket['label']} bucket's adapter info{rest}{soft_why}"
            want = {**bucket["webgpu"], **soft}
            self.row("webgl", "gpu.webgpu.adapter", adapter, want, key="webgl_identity", reason=why)
        elif mode == "masked" and "webgpu_adapter_masked" in self.host.features:
            empty = {**dict.fromkeys(("vendor", "architecture", "device", "description"), ""), **soft}
            why = f"GPUAdapterInfo strings are empty: no bucket ({no_bucket}){rest}{soft_why}"
            self.row("webgl", "gpu.webgpu.adapter", adapter, empty, key="webgl_identity", reason=why)
        elif mode == "masked":
            why = "GPUAdapterInfo names this host's GPU (this build lacks webgpu_adapter_masked)"
            self.row("webgl", "gpu.webgpu.adapter", adapter, plan="INFO", reason=why)
        self._gpu_power(mode, ident, info, where)
        if len(ident) == 1 and mode != "masked":  # host, or nothing captured to report
            return
        try:
            self.env["webgl_identity"] = WebGLIdentity.model_validate(ident).model_dump(mode="json", exclude_none=True)
        except ValidationError as e:  # nothing of it is applied: no row may claim otherwise
            for row, key in self.rows:
                if key == "webgl_identity":
                    row.plan, row.reason = "UNSUPPORTED", f"refused: {e.errors()[0]['msg']}"

    def _gpu_power(self, mode: str, ident: dict[str, Any], default: dict[str, str], where: str) -> None:
        """The GPU each powerPreference reaches (collector 1.14.0). Chrome on Windows, Android and an Apple Silicon Mac
        answer every one with the same GPU, which the identity's strings already are; on a Mac with two GPUs Chrome
        sorts them by the preference (WebGL contexts and WebGPU adapters): the other GPU's strings for that preference
        (patch 0126, the identity's "power"). Adds them to `ident` and plans the two rows."""
        p_gl, p_gpu = "gpu.webgl.power_preference", "gpu.webgpu.adapters"
        gl, adapters = self.val("gpu", "webgl.power_preference"), self.val("gpu", "webgpu.adapters")
        names = ("unmasked_vendor", "unmasked_renderer")
        strings = ("vendor", "architecture", "device", "description")
        gl1 = gl.get("webgl") if isinstance(gl, dict) else None
        seen_gl = {k: {n: e.get(n) for n in names} for k, e in (gl1 or {}).items()
                   if k in POWER and isinstance(e, dict)}  # fmt: skip
        seen_gpu = {k: {n: a.get(n) for n in strings} for k, a in (adapters or {}).items()
                    if k in POWER and isinstance(a, dict)}  # fmt: skip
        if not (seen_gl.get("default") or {}).get("unmasked_renderer"):
            seen_gl = {}  # no context, or no WEBGL_debug_renderer_info on the device: no strings to report
        if "default" not in seen_gpu or not default:
            seen_gpu = {}  # the default adapter's strings are the ones the others fall back to
        split = {k for k, e in seen_gl.items() if e != seen_gl["default"]}
        split |= {k for k, a in seen_gpu.items() if a != seen_gpu["default"]}
        rows = [(p, adapters if p == p_gpu else gl, seen) for p, seen in ((p_gl, seen_gl), (p_gpu, seen_gpu)) if seen]
        if not rows:
            for p in (p_gl, p_gpu):
                self.row("webgl", p, self.val("gpu", p.removeprefix("gpu.")), plan="NOT_REQUESTED",
                         reason="not captured on the device")  # fmt: skip
            return
        native = "gpu_power_preference" in self.host.features
        if mode != "device" or self.webkit_session or (split and not native):
            why = (
                f"every powerPreference answers as the default (GPU identity {mode})"
                if mode != "device"
                else "WebKit reports one GPU for every powerPreference"
                if self.webkit_session
                else "this build lacks patch 0126 (gpu_power_preference): every powerPreference answers as the default"
            )
            plan: Plan = "UNSUPPORTED" if split and mode == "device" else "INFO"
            for p, source, _ in rows:
                alt = ON_DEVICE if plan == "UNSUPPORTED" else ""
                self.row("webgl", p, source, plan=plan, reason=why, alternative=alt)
            return
        power: dict[str, Any] = {}
        for k in sorted(split - {"default"}):
            own: dict[str, Any] = {n: v for n, v in seen_gl.get(k, {}).items() if v and v != ident.get(n)}
            if webgpu := {n: v for n, v in seen_gpu.get(k, {}).items() if v and v != default.get(n)}:
                own["webgpu"] = webgpu
            if own:
                power[k] = own
        if power:
            ident["power"] = power
        why = (
            "the other GPU's strings for its powerPreference (patch 0126), the default's for the rest"
            if split
            else "every powerPreference reaches the same GPU, as on the device (Chrome on Windows: crbug.com/369219127)"
        )

        def caps_of(k: str) -> tuple[Any, Any]:  # seen_gpu's keys are adapters' dict entries
            return adapters[k].get("features"), adapters[k].get("limits")

        caps = sorted(k for k in seen_gpu if caps_of(k) != caps_of("default"))
        for p, source, seen in rows:
            if p == p_gpu and where not in ("software", "host"):
                self.row("webgl", p, source, plan="UNSUPPORTED", reason=where, alternative=ON_DEVICE)
            elif p == p_gpu:
                extra = f"; features and limits stay the default adapter's (the device's {', '.join(caps)} differ)"
                self.row("webgl", p, source, seen, key="webgl_identity", reason=why + (extra if caps else ""))
            else:
                self.row("webgl", p, source, seen, key="webgl_identity", reason=f"{why}; {REPORTED_ONLY}")

    def safari_protection(self) -> bool:
        """A WebKit session of a Mac's or an iPhone's Safari captured with its advanced fingerprinting protection on, on
        a library with 0087 (a Mac) or 0103 (an iPhone): WebKit's own protection runs (LDS_FINGERPRINTING_PROTECTIONS),
        the device's own noise and screen."""
        from lds.devicelab import engines  # engines imports this module

        afp = engines.safari_protection(self.docs)
        return bool(self.webkit_session and afp and engines.PROTECTION_FEATURE[afp] in self.host.webkit_features)

    def noise(self) -> None:
        cfg = self.cfg
        noised = noised_surfaces(cfg)
        if noised and self.safari_protection():  # one browser's noise, as on the device: never LDS's on top of it
            self.row("browser", "fingerprint.noise", None, plan="NOT_REQUESTED", reason=SAFARI_PROTECTION_NOISE)
            return
        if not noised:
            why = "noise mode device: the browser's own canvas, WebGL and audio output"
            self.row("browser", "fingerprint.noise", None, plan="NOT_REQUESTED", reason=why)
        elif cfg.noise_seed is None:
            why = "the lab profile has no noise seed yet: save it once"
            self.row("browser", "fingerprint.noise", None, plan="UNSUPPORTED", reason=why)
        else:
            self.env |= {"noise": "profile", "noise_seed": cfg.noise_seed}
            some = len(noised) < len(SURFACES)
            realtime = cfg.noise_realtime and "audio" in noised  # a realtime context's inputs too
            if some or realtime:  # per surface: --lds-noise-surfaces; resolve() fails closed
                self.env["noise_surfaces"] = [*noised, *(["audio_realtime"] if realtime else [])]
            why = (
                NOISE_REASON
                + (f"; on {', '.join(noised)} only (--lds-noise-surfaces)" if some else "")
                + ("; also on a realtime AudioContext's inputs (audio_realtime)" if realtime else "")
            )
            why += f"; {low_bits_note(self.host.webkit_features if self.webkit_session else self.host.features)}"
            self.row("browser", "fingerprint.noise", None, "profile", key="noise", reason=why)
        if not cfg.noise_readback:
            return
        if self.env.get("noise") == "profile":
            self.env["noise_readback"] = True
            self.row("browser", "fingerprint.noise_readback", None, True, key="noise_readback", reason=READBACK_REASON)
        else:
            why = "the noise is not on (noise mode profile with a seed): getImageData stays exact"
            self.row("browser", "fingerprint.noise_readback", None, plan="NOT_REQUESTED", reason=why)

    def _limits(self, caps: dict[str, Any], webgl2: bool, patched: bool, seen: dict[str, Any] | None) -> None:
        """Every captured limit at or below this renderer's (REPORTED_LIMITS: any), at or above the ES minimum: ANGLE
        reports and enforces it for every WebGL context (patch 0020), shaders included."""
        merged = merge_limits(*(self.val("gpu", f"{c}.limits") for c in ("webgl", "webgl2")[: 1 + webgl2]))
        if not merged:
            self.row("webgl", "gpu.webgl.limits", None, plan="NOT_REQUESTED", reason="not captured")
            return
        if self.cfg.webgl.limits == "host":
            self.row("webgl", "gpu.webgl.limits", merged, plan="NOT_REQUESTED", reason="host limits kept")
            return
        if not patched:
            self.row("webgl", "gpu.webgl.limits", merged, plan="UNSUPPORTED", reason=NO_PATCH, alternative=PATCH_ALT)
            return
        angle = "webgl_caps_angle" in self.host.features
        host = merge_limits((seen or {}).get("webgl.limits"), (seen or {}).get("webgl2.limits"))
        ref = gpu.table()["swiftshader"]
        stock = merge_limits(ref["webgl.limits"], ref["webgl2.limits"]) if self._software() else {}
        # masked: the launch's gpu.lower takes the lower of the device's and its bucket's, so the plan does too
        bucket = self._masked_bucket()[0] if self.identity() == "masked" else None
        own = gpu.bucket_caps(bucket).limits if bucket else {}
        out: dict[str, int] = {}
        # ANGLE answers GL_MAX_VARYING_COMPONENTS as maxVaryingVectors * 4 (Context.cpp), never maxVaryingComponents
        dv = merged.get("MAX_VARYING_VECTORS")
        bv_vec, hv_vec = own.get("MAX_VARYING_VECTORS"), host.get("MAX_VARYING_VECTORS")
        tv = bv_vec if isinstance(dv, int) and isinstance(bv_vec, int) and bv_vec < dv else dv
        vec_floor = 15 if webgl2 else 8
        if (
            angle
            and isinstance(tv, int)
            and not isinstance(tv, bool)
            and tv >= vec_floor
            and not (isinstance(hv_vec, int) and tv > hv_vec)
        ):
            eff_vectors: int | None = tv
        else:
            eff_vectors = hv_vec if isinstance(hv_vec, int) else None
        for name, device in sorted(merged.items()):
            p, hv, bv = f"gpu.webgl.limits.{name}", host.get(name), own.get(name)
            lowered = isinstance(device, int) and isinstance(bv, int) and bv < device
            target = bv if lowered else device
            note = (
                f"; the {bucket['label']} bucket's under masked (the device's {device})" if lowered and bucket else ""
            )
            mins = None if name in EXT_PARAM_LIMITS else WEBGL_LIMITS.get(name)  # a range: extension_parameters
            floor = None if mins is None else mins[1] if webgl2 or mins[0] is None else mins[0]
            low = name == "MIN_PROGRAM_TEXEL_OFFSET"  # negative: lowered towards -8
            if floor is None or not isinstance(target, int) or isinstance(target, bool):
                self.row("webgl", p, device, plan="UNSUPPORTED", reason="LDS has no mechanism for this value")
            elif not angle and name not in SIZE_LIMITS:
                self.row("webgl", p, device, plan="UNSUPPORTED", reason=NO_ANGLE, alternative=ANGLE_ALT)
            elif (target > floor) if low else (target < floor):
                why = f"{'above' if low else 'below'} the WebGL{2 if webgl2 else 1} {'maximum' if low else 'minimum'}"
                self.row("webgl", p, device, plan="UNSUPPORTED", reason=f"{why} {floor}{note}")
            elif name not in REPORTED_LIMITS and isinstance(hv, int) and ((target < hv) if low else (target > hv)):
                why = f"this renderer allows only {hv}; " + RAISE
                if name == "MAX_SAMPLES":
                    why = f"this renderer rasterizes at most {hv} samples{self._msaa_hint()}"
                elif name in RAISED_MOST and self._software() and "swiftshader_limits" in self.host.features:
                    why = f"SwiftShader supports at most {hv} with its raised limits (patch 0023): {RAISED_MOST[name]}"
                self.row("webgl", p, device, plan="UNSUPPORTED", reason=why + note, alternative=ON_DEVICE)
            elif name == "MAX_VARYING_COMPONENTS" and angle and eff_vectors is not None and target != eff_vectors * 4:
                why = (
                    f"ANGLE reports MAX_VARYING_COMPONENTS as 4 * MAX_VARYING_VECTORS "
                    f"({eff_vectors * 4} for {eff_vectors} vectors), not {target}"
                )
                self.row("webgl", p, device, plan="UNSUPPORTED", reason=why + note, alternative=ON_DEVICE)
            else:
                out[name] = target
                why = (
                    "reported only (ANGLE enforces the per-stage limits)" + ("" if lowered else ": the device's value")
                    if name in REPORTED_LIMITS
                    else "lowered in ANGLE: reported, enforced and seen by the shader compiler"
                    if angle
                    else "clamped (min of host and target), enforced by the GPU process"
                )
                s = stock.get(name)
                drawn = DRAWN_MOST.get(name) if stock and "swiftshader_viewport" in self.host.features else None
                if drawn and target > drawn:
                    why += f"; reported: SwiftShader draws at most {drawn} pixels across (patch 0023 clamps the one "
                    why += "it draws)"
                elif name not in REPORTED_LIMITS and not low and isinstance(s, int) and target > s:
                    why += f"; above SwiftShader's stock {s}: supported by its raised limits (patch 0023)"
                self.row("webgl", p, device, target, key="webgl_caps", reason=why + note)
        if angle and "webgl_caps_ext_params" in self.host.features:  # the values extensions add (patch 0020)
            params = ext_param_limits(self.val("gpu", "webgl.extension_parameters"))
            out |= {k: min(v, own.get(k, v)) for k, v in params.items()}
        caps["limits"] = out

    def _webkit_limits(self, caps: dict[str, Any], webgl2: bool, patched: bool) -> None:
        merged = merge_limits(*(self.val("gpu", f"{c}.limits") for c in ("webgl", "webgl2")[: 1 + webgl2]))
        if not merged:
            self.row("webgl", "gpu.webgl.limits", None, plan="NOT_REQUESTED", reason="not captured")
            return
        # WebKit's 0018 lowers ANGLE's caps, shader-visible limits too; Chromium's 0005 the size limits only
        table = {**WEBGL_CLAMPABLE_LIMITS, **WEBKIT_CLAMPABLE_LIMITS}
        clampable = {k: v for k, v in merged.items() if k in table and isinstance(v, int)}
        other = sorted(k for k in merged if k not in clampable)
        if other:
            self.row(
                "webgl",
                "gpu.webgl.limits.other",
                {k: merged[k] for k in other},
                plan="UNSUPPORTED",
                reason="patch 0018 cannot lower these (reported only, or enforced by the GPU driver)",
                alternative=ON_DEVICE,
            )
        if self.cfg.webgl.limits == "host":
            self.row("webgl", "gpu.webgl.limits", clampable, plan="NOT_REQUESTED", reason="host limits kept")
            return
        if not patched:
            self.row(
                "webgl",
                "gpu.webgl.limits",
                clampable,
                plan="UNSUPPORTED",
                reason=NO_WEBKIT_PATCH,
                alternative=WEBKIT_PATCH_ALT,
            )
            return
        out: dict[str, int] = {}
        for name, target in sorted(clampable.items()):
            p = f"gpu.webgl.limits.{name}"
            if name in WEBKIT_CLAMPABLE_LIMITS:  # a WebKit session only (table)
                low, high = WEBKIT_CLAMPABLE_LIMITS[name]
                why, bad = f"outside what WebGL allows ({low}..{high})", not low <= target <= high
            else:
                floor = WEBGL_CLAMPABLE_LIMITS[name][1 if webgl2 else 0]
                why, bad = f"below the WebGL{2 if webgl2 else 1} minimum {floor}", target < floor
            if bad:
                self.row("webgl", p, target, plan="UNSUPPORTED", reason=why)
            else:
                out[name] = target
                self.row(
                    "webgl",
                    p,
                    target,
                    target,
                    key="webgl_caps",
                    reason="clamped (min of host and target), enforced by the GPU process",
                )
        caps["limits"] = {k: v for k, v in out.items() if k not in WEBKIT_CLAMPABLE_LIMITS}
        if webkit_only := {k: v for k, v in out.items() if k in WEBKIT_CLAMPABLE_LIMITS}:
            caps["webkit_limits"] = webkit_only  # 0018 only: Chromium's switch never carries them

    def _precision(self, caps: dict[str, Any], webgl2: bool, patched: bool, seen: dict[str, Any] | None) -> None:
        """getShaderPrecisionFormat as on the device (patch 0020): each format at or below this renderer's."""
        prec = self.val("gpu", "webgl.precision")
        if not isinstance(prec, dict) or not prec:
            self.row("webgl", "gpu.webgl.precision", prec, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        if self.cfg.webgl.limits == "host":
            self.row("webgl", "gpu.webgl.precision", prec, plan="NOT_REQUESTED", reason="host limits kept")
            return
        if not patched or "webgl_caps_angle" not in self.host.features:
            self.row("webgl", "gpu.webgl.precision", prec, plan="UNSUPPORTED", reason=NO_ANGLE, alternative=ANGLE_ALT)
            return
        host = (seen or {}).get("webgl.precision")
        host = host if isinstance(host, dict) else {}
        ok: dict[str, list[int]] = {}
        above: dict[str, Any] = {}
        for key, v in sorted(prec.items()):
            shader, _, kind = key.partition(".")
            floor = WEBGL_PRECISION[kind][webgl2] if kind in WEBGL_PRECISION else None
            own = host.get(key)
            if floor is None or shader not in ("VERTEX_SHADER", "FRAGMENT_SHADER") or not isinstance(v, list):
                continue  # not a format the capture page records: the snapshot's validation reports it
            if len(v) != 3 or any(not isinstance(x, int) or x < f for x, f in zip(v, floor, strict=False)):
                above[key] = v  # below the GLSL ES minimum: nothing conforming reports it
            elif isinstance(own, list) and any(a > b for a, b in zip(v, own, strict=False)):
                above[key] = v
            else:
                ok[key] = v
        if ok:
            caps["precision"] = ok
            why = "getShaderPrecisionFormat reports the device's ranges (ANGLE); the arithmetic behind them: "
            why += "gpu.webgl.computed_precision"
            self.row("webgl", "gpu.webgl.precision", prec, ok, key="webgl_caps", reason=why)
        if above:
            why = "above this renderer's precision or below the GLSL ES minimum; " + RAISE
            self.row("webgl", "gpu.webgl.precision.above_host", above, plan="UNSUPPORTED", reason=why,
                     alternative=ON_DEVICE)  # fmt: skip

    def _samples(self, caps: dict[str, Any], webgl2: bool, patched: bool, seen: dict[str, Any] | None) -> None:
        """WebGL2 getInternalformatParameter(RENDERBUFFER, format, SAMPLES) as on the device (patch 0020): a format
        whose counts this renderer all has."""
        dev = self.val("gpu", "webgl2.samples")
        if not webgl2:
            return
        if not isinstance(dev, dict) or not dev:
            self.row("webgl", "gpu.webgl2.samples", dev, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        if self.cfg.webgl.limits == "host":
            self.row("webgl", "gpu.webgl2.samples", dev, plan="NOT_REQUESTED", reason="host limits kept")
            return
        if not patched or "webgl_caps_angle" not in self.host.features:
            self.row("webgl", "gpu.webgl2.samples", dev, plan="UNSUPPORTED", reason=NO_ANGLE, alternative=ANGLE_ALT)
            return
        host = (seen or {}).get("webgl2.samples")
        ok: dict[str, list[int]] = {}
        above: dict[str, Any] = {}
        one = "webgl_caps_samples_one" in self.host.features  # a device's 1 listed where a format multisamples
        # Patch 0020 lists no count above the applied MAX_SAMPLES, as every later Chrome does.
        max_samples = (caps.get("limits") or {}).get("MAX_SAMPLES")
        if not isinstance(max_samples, int):
            merged = merge_limits(*(self.val("gpu", f"{c}.limits") for c in ("webgl", "webgl2")))
            max_samples = merged.get("MAX_SAMPLES") if isinstance(merged, dict) else None
        for fmt, counts in sorted(dev.items()):
            own = host.get(fmt) if isinstance(host, dict) else None
            if fmt not in SAMPLE_FORMATS or not isinstance(counts, list) or not all(isinstance(c, int) for c in counts):
                continue
            over_max = isinstance(max_samples, int) and any(c > max_samples for c in counts)
            if over_max or (isinstance(own, list) and not set(counts) <= {*own, *([1] if one and own else [])}):
                above[fmt] = counts
            else:
                ok[fmt] = counts
        if ok:
            caps["samples"] = ok
            why = (
                "the device's sample counts per renderbuffer format, lowered in ANGLE (renderbufferStorageMultisample "
            )
            why += "rounds up to them)"
            self.row("webgl", "gpu.webgl2.samples", dev, ok, key="webgl_caps", reason=why)
        if above:
            why = "this renderer has fewer samples" + self._msaa_hint()
            if isinstance(max_samples, int) and any(
                isinstance(c, list) and any(isinstance(n, int) and n > max_samples for n in c) for c in above.values()
            ):
                why = (
                    f"a count above the device's MAX_SAMPLES ({max_samples}); ANGLE lists none above it "
                    "(patch 0020), as Chrome 157 and later"
                )
            self.row("webgl", "gpu.webgl2.samples.above_host", above, plan="UNSUPPORTED", reason=why,
                     alternative=ON_DEVICE)  # fmt: skip

    def _msaa_hint(self) -> str:
        """What would rasterize more samples than this renderer."""
        if not self._software():
            return "; SwiftShader rasterizes 2, 4, 8 and 16 (WebGL backend swiftshader)"
        if not {"swiftshader_limits", "swiftshader_msaa"} <= self.host.features:
            return (
                "; an LDS build with patches 0023 and 0025 (features swiftshader_limits, swiftshader_msaa) has 2, 8 "
                "and 16 samples on SwiftShader"
            )
        return ""

    def _msaa_levels(self, webgl2: bool, seen: dict[str, Any] | None) -> None:
        """MSAA as the device rasterizes it: the capture's distinct coverage levels of a resolved edge
        per sample count (webgl2.msaa_levels), which this renderer must give for the same counts; the session's
        capture page measures them again. SwiftShader's 2, 4, 8 and 16 samples sit at the standard locations."""
        p, dev = "gpu.webgl2.msaa_levels", self.val("gpu", "webgl2.msaa_levels")
        if not webgl2:
            return
        if not isinstance(dev, dict) or not dev:
            self.row("webgl", p, dev, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        host = (seen or {}).get("webgl2.msaa_levels")
        if not isinstance(host, dict) or not host:
            why = "this host's GPU has not been measured with this build yet (a session without WebGL restrictions "
            self.row("webgl", p, dev, plan="INFO", reason=why + "records it)")
            return
        same = {n: v for n, v in sorted(dev.items()) if host.get(n) == v}
        if same:
            why = "the device's sample counts rasterized "
            why += (
                "by SwiftShader at the standard sample locations (patch 0025): as many coverage levels per count"
                if self._software()
                else "by this host's GPU: as many coverage levels per count"
            )
            self.row("webgl", p, dev, same, key="webgl_caps", reason=why)
        if other := {n: v for n, v in sorted(dev.items()) if n not in same}:
            why = f"this renderer gives {_few([f'{n}: {host.get(n)}' for n in other])} coverage levels per count"
            why += self._msaa_hint() or "; the device's sample locations are not the standard ones"
            self.row("webgl", f"{p}.differs", other, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)

    def _max_contexts(self) -> None:
        """Active WebGL contexts of a page (patch 0021): the captured limit; Chrome on Android's 8 when the capture
        predates the probe (a compile-time constant of every Chrome on Android)."""
        n = self.val("gpu", "webgl.max_contexts")
        android = self.val("platform", "os_family") == "android" and self.val("browser", "engine") == "blink"
        why = "a page's active WebGL contexts before the oldest is lost; workers keep 4"
        if not isinstance(n, int) and android:
            n, why = CHROME_ANDROID_CONTEXTS, f"Chrome on Android's limit ({why}); {NOT_CAPTURED}"
        if not isinstance(n, int):
            self.row("webgl", "gpu.webgl.max_contexts", None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            return
        self.setenv("webgl", "gpu.webgl.max_contexts", "webgl_max_contexts", self.val("gpu", "webgl.max_contexts"), n,
                    reason=why)  # fmt: skip

    def _shaders(self, renderer: str | None) -> str | None:
        """How this session answers getTranslatedShaderSource for a reported renderer (gpu.translated_shader)."""
        return gpu.translated_shader(renderer, "swiftshader" if self._software() else "gpu", self.host.features)

    def _translated_shader(self, webgl2: bool) -> None:
        """getTranslatedShaderSource in the language of the device's ANGLE backend, checked against the
        capture's webgl.translated_shader (collector 1.5.0: the language and hashes of a fixed shader pair): with GPU
        identity 'device', patch 0026 translates for D3D11, Metal or OpenGL ES with that backend's options while
        rendering stays on this host's; a Vulkan device's is SwiftShader's own (ANGLE Vulkan)."""
        p, dev = "gpu.webgl.translated_shader", self.val("gpu", "webgl.translated_shader")
        renderer = (self.env.get("webgl_identity") or {}).get("unmasked_renderer")
        how, want = self._shaders(renderer), gpu.shader_language(renderer)
        if not renderer and isinstance(dev, dict):
            why = "GPU identity is not 'device': the session's own backend translates, as its strings say"
            self.row("webgl", p, dev, plan="INFO", reason=why)
        if not renderer or how is None or want is None:  # hidden: gpu.*.extensions.hidden_by_identity says why
            return
        why = (
            f"{want} from ANGLE's own translator for the device's backend with that backend's options "
            f"({gpu.shader_output(renderer)}, patch 0026); rendering stays on this host's backend"
            if how == "output"
            else "SwiftShader's SPIR-V: ANGLE's Vulkan backend, the device's own"
        )
        if not isinstance(dev, dict):
            why += f"; the language of the captured renderer ({NOT_CAPTURED})"
        elif dev.get("language") != want:
            why += f"; the capture's own language is {dev.get('language')}, the captured renderer's {want} is applied"
        if not webgl2:  # the probe's shaders are ESSL 3.00
            self.row("webgl", p, dev, plan="INFO", reason=f"{why}; {NO_WEBGL2_PROBE}")
            return
        self.row("webgl", p, dev, {"language": want}, key="webgl_identity", reason=why)

    def _render(self, webgl2: bool) -> None:
        """WebGL drawing as the device's GPU class from the capture's calibration probes (collector
        1.5.0: webgl.dither, webgl.filtering, webgl.math): on SwiftShader, ANGLE's stock emulateDithering for a device
        that dithers low-bit targets, filtering weights of the device's precision and transcendental functions with a
        GPU's errors (patch 0027). Plausible: the class's traits, not the device's pixels; the session's capture page
        measures them again. Not captured: LDS's defaults (emulation.webgl_render)."""
        vals = {k: self.val("gpu", k) for k in RENDER_PROBES}
        if not self._software():
            why = "the host GPU dithers, filters and computes its own way; SwiftShader takes the device's traits "
            for k, v in vals.items():
                self.row("webgl", f"gpu.{k}", v, plan="INFO", reason=why + "(WebGL backend swiftshader)")
            return
        if "swiftshader_render" not in self.host.features:
            why = "this Chromium build lacks LDS patch 0027 (feature swiftshader_render): SwiftShader filters with "
            why += "fp32 weights and computes sin, cos and acos with errors of 2^-12.6 and 2^-14, unlike any GPU"
            for k, v in vals.items():
                self.row("webgl", f"gpu.{k}", v, plan="UNSUPPORTED", reason=why, alternative=BUILD_ALT)
            return
        render: dict[str, Any] = {}
        extra = self.val("gpu", "extra_parameters")
        alignment = extra.get("UNIFORM_BUFFER_OFFSET_ALIGNMENT") if isinstance(extra, dict) else None
        requested: dict[str, Any] = {}
        if webgl2 and isinstance(alignment, int) and alignment in (16, 32, 64, 128, 256):
            if "swiftshader_ubo" in self.host.features:
                render["uniform_alignment"] = alignment
                requested["UNIFORM_BUFFER_OFFSET_ALIGNMENT"] = alignment
            elif alignment != 256:
                self.row(
                    "webgl",
                    "gpu.extra_parameters",
                    extra,
                    plan="UNSUPPORTED",
                    reason="this build needs swiftshader_ubo to change the 256-byte alignment",
                )
        formats = extra.get("renderable") if isinstance(extra, dict) else None
        if webgl2 and "packed_targets" in self.host.features and isinstance(formats, dict):
            # D3D11 checks texture and render-target support and the maximum sample
            # count separately for each format, even at the same feature level.
            native = {"RGB565": [0x1907, 0x8363], "RGBA4": [0x1908, 0x8033], "RGB5_A1": [0x1908, 0x8034]}
            rgba8 = [0x1908, 0x1401]
            packed = {k: formats[k] == rgba8 for k, pair in native.items() if formats.get(k) in (pair, rgba8)}
            if packed:
                render["packed_rgba8"] = packed
                requested["renderable"] = {k: formats[k] for k in packed}
        if requested:
            self.row(
                "webgl",
                "gpu.extra_parameters",
                extra,
                requested,
                key="webgl_render",
                reason="SwiftShader uniform alignment and packed color targets",
            )
        default = f"{NOT_CAPTURED}; LDS's defaults apply: "
        dither = vals["webgl.dither"]
        if isinstance(dither, dict) and all(isinstance(dither.get(f), bool) for f in DITHER_FORMATS):
            render["dither"] = on = any(dither[f] for f in DITHER_FORMATS)
            why = (
                "RGB565, RGBA4 and RGB5_A1 targets dithered as ANGLE does on Android (stock emulateDithering), as the "
                "device dithers them"
                if on
                else "not dithered, as on the device"
            )
            self.row("webgl", "gpu.webgl.dither", dither, dict.fromkeys(DITHER_FORMATS, on), key="webgl", reason=why)
        else:
            why = default + "dithered as ANGLE does on Android for a profile that shows Android"
            self.row("webgl", "gpu.webgl.dither", dither, plan="INFO", reason=why)
        filt = vals["webgl.filtering"]
        if (
            isinstance(filt, dict)
            and isinstance(filt.get("bits"), int)
            and filt.get("rounding") in ("nearest", "floor")
        ):
            bits, floor = filt["bits"], filt["rounding"] == "floor"
            fine = bits >= FILTER_FINE
            render |= {"filter_bits": 0 if fine else bits, "filter_floor": floor and not fine}
            why = (
                "the device filters finer than the probe resolves: SwiftShader's own fp32 weights"
                if fine
                else f"linear filtering weights of {bits} bits, {'truncated' if floor else 'rounded to nearest'}, on "
                "SwiftShader (patch 0027): the device's sub-texel precision"
            )
            want = {"bits": min(bits, FILTER_FINE), "rounding": "nearest" if fine else filt["rounding"]}
            self.row("webgl", "gpu.webgl.filtering", filt, want, key="webgl_render", reason=why)
        else:
            why = default + "8-bit weights rounded to nearest, every GPU LDS knows (Vulkan subTexelPrecisionBits)"
            self.row("webgl", "gpu.webgl.filtering", filt, plan="INFO", reason=why)
        math = vals["webgl.math"]
        if isinstance(math, dict) and math and all(_number(v) for v in math.values()):
            errs: dict[str, float] = math  # log2 errors, all numbers
            features = self.host.features

            def drawn(on: bool) -> tuple[bool, bool, dict[str, float]]:
                """math_precise, tan_rcp and what SwiftShader then shows, with patch 0027's math on or off."""
                modes = on and "swiftshader_math_modes" in features
                precise = modes and errs.get("sin_large", errs.get("sin", 0.0)) <= MATH_PRECISE
                coarse_tan = modes and errs.get("tan", MATH_GPU) > MATH_GPU  # a GPU's fast reciprocal (a Mali's)
                items = ["math", *(["math_precise"] * precise), *(["tan_rcp12"] * coarse_tan)] if on else ["stock"]
                return precise, coarse_tan, {k: v for i in ["fp32", *items] for k, v in SWIFTSHADER_MATH[i].items()}

            def fits(shown: dict[str, float]) -> int:
                return sum(abs(shown[k] - v) <= MATH_SLACK for k, v in errs.items() if k in shown)

            # math on where more of the device's functions fall within the report's factor 8 than without; a tie (no
            # function SwiftShader's table knows) by the device's sin, cos and acos, a GPU's or SwiftShader's own
            math_on, math_off = fits(drawn(True)[2]), fits(drawn(False)[2])
            gpu_like = all(errs.get(k, MATH_GPU) <= MATH_GPU for k in ("sin", "cos", "acos"))
            gpu_class = math_on > math_off or (math_on == math_off and gpu_like)
            precise, coarse_tan, shown = drawn(gpu_class)
            render |= {"math": gpu_class, "math_precise": precise, "tan_rcp": coarse_tan}
            # the honest row (§10.5): what SwiftShader shows further from the device's than a factor 8 is not asked
            apart = {k: v for k, v in errs.items() if k in shown and abs(shown[k] - v) > MATH_SLACK}
            why = (
                "sin, cos, tan and acos with a GPU's few-ulp errors on SwiftShader (patch 0027): each function's "
                "largest error within a factor 8 of the device's, not its own values"
                + ("; reduced as accurately as the device's (math_precise)" if precise else "")
                + ("; tan with a 12-bit reciprocal, as coarse as the device's (tan_rcp12)" if coarse_tan else "")
                if gpu_class
                else "the device's math is as coarse as SwiftShader's own: SwiftShader's own functions"
            )
            asked = {k: v for k, v in math.items() if k not in apart}
            if apart:
                lost = ", ".join(f"{k} 2^{shown[k]:g} (the device's 2^{v:g})" for k, v in sorted(apart.items()))
                self.row("webgl", "gpu.webgl.math.other", apart, plan="UNSUPPORTED", alternative=ON_DEVICE,
                         reason=f"SwiftShader computes {lost}: further from the device's than a factor 8, and patch "
                         "0027 shapes only sin, cos, tan and acos, together")  # fmt: skip
            if not webgl2:  # the probe reads float bits with WebGL2's floatBitsToUint
                self.row("webgl", "gpu.webgl.math", math, plan="INFO", reason=f"{why}; {NO_WEBGL2_PROBE}")
            elif not asked:
                self.row("webgl", "gpu.webgl.math", math, plan="INFO", reason=f"{why}; none within a factor 8")
            else:
                self.row("webgl", "gpu.webgl.math", math, asked, key="webgl_render", reason=why)
        else:
            why = default + "transcendental functions with a GPU's few-ulp errors"
            self.row("webgl", "gpu.webgl.math", math, plan="INFO", reason=why)
        if render:
            self.env["webgl_render"] = WebGLRender.model_validate(render).model_dump(mode="json")

    def audio(self) -> None:
        a = self.cfg.audio
        rate, channels = self.val("audio", "sample_rate"), self.val("audio", "max_channel_count")
        rate_req = a.sample_rate or (round(rate) if isinstance(rate, int | float) else None)
        ch_req = a.channels or (min(max(channels, 1), 8) if isinstance(channels, int) else None)
        if a.source == "host":  # offered only where this host runs the profile's platform (host_choices)
            self.row("audio", "audio.output", {"sample_rate": rate, "channels": channels}, "host", plan="INFO",
                     reason=HOST_DIMENSION.format(what="audio output format"))  # fmt: skip
        elif not self.webkit_session and not self.host.audio_output:
            why = "needs Chromium patch 0068 (audio_live) or PulseAudio on Linux" + (
                "" if self.host.host_os == "linux" else f" (host: {self.host.host_os})"
            )
            for name, v in (("audio.sample_rate", rate), ("audio.max_channel_count", channels)):
                self.row("audio", name, v, plan="UNSUPPORTED", reason=why, alternative="an LDS build with patch 0068")
        elif rate_req is None or ch_req is None:
            self.row(
                "audio",
                "audio.output",
                {"sample_rate": rate, "channels": channels},
                plan="NOT_REQUESTED",
                reason="sample rate or channel count not captured",
            )
        else:
            out: dict[str, Any] = {"sample_rate": rate_req, "channels": ch_req}
            frames = self._buffer_frames(rate, rate_req)
            if frames:
                out["buffer_frames"] = frames
            if env_error("audio_output", out):
                self.row(
                    "audio",
                    "audio.sample_rate",
                    rate,
                    plan="UNSUPPORTED",
                    reason=f"{rate_req} Hz is outside 8000..192000",
                )
            else:
                self.env["audio_output"] = out
                self.row("audio", "audio.sample_rate", rate, rate_req, key="audio_output")
                self.row(
                    "audio",
                    "audio.max_channel_count",
                    channels,
                    ch_req,
                    key="audio_output",
                    reason="" if ch_req == channels or a.channels else "limited to 1..8 channels",
                )
        latency, planned = self.val("audio", "base_latency"), self.env.get("audio_output") or {}
        if frames := planned.get("buffer_frames"):
            rate_out = planned["sample_rate"]
            self.row(
                "audio",
                "audio.base_latency",
                latency,
                max(frames, 128) / rate_out,
                key="audio_output",
                reason=f"the device's output buffer, {frames} frames (the stock --audio-buffer-size), at {rate_out} Hz"
                + ("" if rate_out == rate else f" instead of the device's {rate} Hz"),
            )
        elif latency is None:
            self.row("audio", "audio.base_latency", None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
        else:
            why = (
                "no audio output is planned (it needs the sample rate, and patch 0068 or PulseAudio)"
                if not planned
                else "it is no buffer of 128..8192 frames at the captured sample rate"
            )
            self.row("audio", "audio.base_latency", latency, plan="INFO", reason=f"not applied: {why}")
        out_latency = self.val("audio", "output_latency")
        if (
            planned
            and isinstance(out_latency, int | float)
            and 0 < out_latency <= 1
            and "audio_output_latency" in (self.host.webkit_features if self.webkit_session else self.host.features)
        ):
            planned["output_latency"] = out_latency  # self.env's audio_output
            self.row("audio", "audio.output_latency", out_latency, out_latency,
                     key="output_latency" if self.webkit_session else "audio_output",
                     reason=OUTPUT_LATENCY_REASON)  # fmt: skip
        else:
            why = (
                # the capture's note, e.g. "the context was not running (no user gesture)": the capture page (8) reads
                # it again while the microphone is allowed, then a context runs without a tap
                self._why_missing("audio.output_latency", NOT_CAPTURED)
                if not isinstance(out_latency, int | float)
                else f"the capture's {out_latency} is not the output's latency (0 until the context has rendered: "
                "collectors before 1.12.2 read Chrome's right after new AudioContext())"
                if out_latency <= 0
                else "no audio output is planned"
                if not planned
                else "this build has no audio_output_latency (Chromium patch 0085, WebKit 0076)"
            )
            self.row(
                "audio",
                "audio.output_latency",
                out_latency,
                plan="INFO",
                reason=f"the output's hardware latency (0 before the context renders), not set from the device: {why}; "
                "the engine's own (three buffers of Chromium's silent output, GStreamer's, Cocoa's 512 frames)",
            )
        self.compared("audio")  # resolve() notes profile noise

    def _buffer_frames(self, rate: Any, rate_req: int | None) -> int | None:
        """The device's output buffer in frames: Chromium's AudioContext.baseLatency is max(frames, 128) / sampleRate,
        so the captured latency times the captured rate, when it is a whole buffer Chromium's PulseAudio output takes
        (--audio-buffer-size, 128..8192)."""
        latency = self.val("audio", "base_latency")
        if not isinstance(latency, int | float) or not isinstance(rate, int | float) or rate <= 0 or not rate_req:
            return None
        frames = round(latency * rate)
        return frames if 128 <= frames <= 8192 and frames / rate == latency else None

    def _webkit_engine_rows(self, features: frozenset[str]) -> None:
        """A WebKit session's engine-wide rows a page cannot read directly (INFO in the report): canvas and text without
        this host's traits (patch 0038; the canvas rows compare its effect) and the prefix's ICU (Intl's data)."""
        from lds.devicelab import engines
        from lds.runtime import webkit

        if self.host.host_os == "macos":  # the Cocoa port: Apple's own rasterisers and ICU, as Safari's
            self.row("browser", engines.RASTER, None, {"skia": "portable", "text": "apple"}, "INFO",
                     reason=engines.COCOA_RASTER)  # fmt: skip
            self.rows[-1][0].mechanism = OWN
            self.row("browser", engines.INTL, None, {"icu": "apple"}, "INFO", reason=engines.COCOA_ICU)
            self.rows[-1][0].mechanism = OWN
            return
        if "portable_raster" in features:
            self.row("browser", engines.RASTER, None, {"skia": "portable", "text": "apple"}, key="raster",
                     reason=engines.RASTER_REASON)  # fmt: skip
            self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = PATCHED, "plausible"
        else:
            self.row("browser", engines.RASTER, None, {"skia": "portable", "text": "apple"}, "UNSUPPORTED",
                     reason=f"{engines.not_applied('raster')}: Skia takes this host's CPU paths and its font settings",
                     alternative=ON_DEVICE)  # fmt: skip
            self.rows[-1][0].mechanism = UNSUPPORTED
        if "apple_icu" in features:
            tz = webkit.icu_tz_version(webkit.prefix()) or "unknown"  # this host's sessions' prefix
            why = engines.ICU_REASON.format(tz=tz)
            self.row("browser", engines.INTL, None, {"icu": "apple"}, key="intl", reason=why)
            self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = engines.ICU, "class"
        else:
            self.row("browser", engines.INTL, None, {"icu": "apple"}, "UNSUPPORTED", reason=engines.NO_ICU,
                     alternative=ON_DEVICE)  # fmt: skip
            self.rows[-1][0].mechanism = UNSUPPORTED

    def compared(self, adapter: Adapter) -> None:
        """Rows for the engine's output on the capture's recipes (COMPARED) and the device browser's own noise
        (BROWSER_NOISE): a value the device's browser noised is not the device's, so it is not compared."""
        for p, (a, _) in COMPARED.items():
            if a != adapter:
                continue
            category, _, name = p.partition(".")
            view = COMPARED_VIEW.get(p)
            part = CLASS_PART.get(APPLIED_BY.get(p, ""))
            cat = self.class_doc if part and self.class_doc else category  # the CPU class's device: its output
            doc = self.docs.get(cat)
            source, why = doc.value(category, name) if doc else None, noise.noised(self.noised.get(cat, {}), p)
            source = view(source) if view else source
            key = "" if part in self.host_classes else self._applied_by(p)
            reason = APPLIED_REASON.get(key, "")
            own = self.cls == "device"  # an explicit or host class: the capture does not choose it
            if own and key == "raster_arch" and not why and (arch := self._raster_from_capture(source)):
                reason += f"; {arch}: the class whose output on this build is the capture's (the build's probe)"
            elif key in CLASS_PART and not own:
                reason += f"; the {self.cls} class (profile setting)"
            if own and p == "cpu.nan_sign" and source in (127, 255):  # the device CPU's default NaN: ARM's or x86's
                self.env["default_nan"] = "arm" if source == 127 else "x86"
            elif own and p == "cpu.nan_sign" and doc and "arm_wasm" in self.host.features:
                # The deep worker stores the four arithmetic NaNs directly into Wasm memory.
                # Do not infer a class from a partial or mixed result.
                instruction_set = doc.value("cpu", "instruction_set")
                nan = instruction_set.get("nan") if isinstance(instruction_set, dict) else None
                if nan == ["7fc00000"] * 4:
                    self.env["default_nan"] = "arm"
                elif nan == ["ffc00000"] * 4:
                    self.env["default_nan"] = "x86"
            unmatched = self._raster_unmatched(source) if key == "raster_arch" and not why and source else None
            if source is None:
                self.row(a, p, None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            elif why:
                self.row(a, p, source, plan="INFO", reason=f"not the device's own value: {why}; not compared")
            elif part in self.host_classes:
                what = "the CPU class" if self.cls == "host" else f"the {category} output"
                self.row(a, p, source, plan="INFO", reason=HOST_CLASS.format(what=what))
            elif unmatched:  # no class this host runs draws it: the identity's own would only show another value
                self.row(a, p, source, plan="UNSUPPORTED", reason=unmatched, alternative=ON_DEVICE)
            elif (
                key == "font_platform"
                and p == "render.canvas_text"
                and key in self.host.features
                and (self._gpu_canvas_text())
            ):
                self.row(a, p, source, plan="UNSUPPORTED", reason=GPU_CANVAS_TEXT, alternative=ON_DEVICE)
            elif (
                key == "font_platform"
                and p in ("render.text_metrics", "render.text_scripts")
                and (self._oem_android_text())
            ):
                self.row(a, p, source, plan="UNSUPPORTED", reason=OEM_ANDROID_TEXT, alternative=ON_DEVICE)
            elif (
                key == "font_platform" and p in ("render.text_metrics", "render.text_scripts") and self.missing_emoji_3d
            ):
                self.row(a, p, source, plan="UNSUPPORTED", reason=MISSING_ANDROID_EMOJI_3D,
                         alternative="lds fonts fetch emoji-3d")  # fmt: skip
            elif key in ("libm", "audio_arch") and (why_class := self._android_class_mismatch(p, source)):
                self.row(a, p, source, plan="UNSUPPORTED", reason=why_class, alternative=ON_DEVICE)
            elif key:  # mechanisms() makes it UNSUPPORTED on a build or host without the key's mechanism
                self.row(a, p, source, source, key=key, reason=reason)
            else:
                off = p == "browser.tls_hello" and self.env.get("tls_trust_anchor_ids") is False
                reason = TLS_HELLO_SWITCHED if off else COMPARED_REASON
                if p == "render.form_controls" and not self.webkit_session and self.val("browser", "engine") == "blink":
                    captured, running = self._chrome_major(), (self.host.build or {}).get("major")
                    if captured and running and captured != running:
                        reason = f"{FORM_VERSION}{captured}, the session runs Chromium {running}"
                self.row(a, p, source, plan="INFO", reason=reason)
        protection = self.safari_protection()
        for p, (a, surface) in BROWSER_NOISE.items():
            if a != adapter:
                continue
            category, _, name = p.partition(".")
            source, why = self.val(category, name), self.noised.get(category, {}).get(surface)
            if why and protection:  # 0087: WebKit's own protection noises it, as the device's Safari did
                self.row(a, p, COMPARED_VIEW[p](source), plan="INFO", reason=f"{why}; {SAFARI_PROTECTION}")
                self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = PATCHED, "class"
            elif why:
                self.row(a, p, source, plan="INFO", reason=f"{why}; {noise.NOT_REPRODUCED}")
            elif source is None:
                self.row(a, p, None, plan="NOT_REQUESTED", reason=NOT_CAPTURED)
            else:
                self.row(a, p, source, plan="INFO", reason=f"the device's browser does not noise {surface} readouts")

    def _raster_from_capture(self, seen: Any) -> str | None:
        """The raster class (patch 0031) whose CPU canvas on this build is the capture's, when it is not the
        identity's own (emulation.raster_arch): an AVX-512 computer's x64-ml4, a Windows on Arm laptop's arm64, an
        Intel or AMD computer's reciprocal estimates on x64-ml3 (patch 0071); set in the env, the launch passes it. The
        build's outputs per class: the registration probe (gpu.raster_probe)."""
        refs = (self.host.webgl_host or {}).get("gpu.raster")
        if not isinstance(seen, dict) or not isinstance(refs, dict):
            return None
        from lds.runtime.browser import emulation

        same = [a for a, h in refs.items() if isinstance(h, dict) and h and all(seen.get(k) == v for k, v in h.items())]
        if not same:
            return None
        arch = str(same[0]).partition("+")[0]
        vendors = {str(a).partition("+")[2] for a in same} - {""}  # both: the recipe does not tell them apart
        vendor = vendors.pop() if len(vendors) == 1 else ""  # a vendor's estimates name them on any host
        ident = {k: self.env[k] for k in ("user_agent", "client_hints", "platform") if k in self.env}
        env = BrowserEnvironmentConfig.model_validate(ident)
        if arch != emulation.raster_arch(env):
            self.env["raster_arch"] = arch
        if vendor:  # the capture's vendor, kept in the profile even where it is the default (Intel's)
            self.env["raster_vendor"] = vendor
        if "raster_arch" not in self.env and "raster_vendor" not in self.env:
            return None
        return f"{arch} with {'AMD' if vendor == 'amd' else 'Intel'}'s estimates" if vendor else arch

    def _gpu_canvas_text(self) -> bool:
        """An Android identity's capture whose default 2D canvas is its GPU's: canvas_geometry is not the geometry of
        its CPU canvas (canvas_cpu), so its canvas_text is GPU-drawn text (GPU_CANVAS_TEXT)."""
        from lds.runtime.browser import emulation

        ident = {k: self.env[k] for k in ("user_agent", "client_hints", "platform") if k in self.env}
        if emulation.font_platform(BrowserEnvironmentConfig.model_validate(ident)) != "android":
            return False
        geometry, cpu = self.val("render", "canvas_geometry"), self.val("render", "canvas_cpu")
        return (
            isinstance(geometry, str)
            and isinstance(cpu, dict)
            and isinstance(cpu.get("geometry"), str)
            and (cpu["geometry"] != geometry)
        )

    def _raster_unmatched(self, seen: Any) -> str | None:
        """Why the capture's CPU canvas is none of the raster classes this build draws on this host (the build's
        probe, gpu.raster), naming the classes this CPU cannot run (an AVX-512 computer's x64-ml4 on a CPU without
        AVX-512); None when one matches, or without a probe to compare with."""
        refs = (self.host.webgl_host or {}).get("gpu.raster")
        if not isinstance(seen, dict) or not isinstance(refs, dict) or not refs:
            return None
        if any(isinstance(h, dict) and h and all(seen.get(k) == v for k, v in h.items()) for h in refs.values()):
            return None
        from lds.runtime.browser import emulation

        why = f"the capture's CPU canvas is none of the raster classes this host runs ({', '.join(sorted(refs))})"
        needs = emulation.raster_cpu(self.host.features)
        for arch in needs:
            if missing := emulation.cpu_missing(arch, needs):
                why += f"; {arch} needs {', '.join(missing)}, which this CPU lacks"
        return why

    def _android_emoji_3d(self) -> bool:
        """Chrome's GMS Core font query can return Noto 3D (compat=none). Identify it by the
        measured bitmap boxes across faces, variation selectors and flags, independent of version."""
        if self.cfg.fonts.source != "device" or self.val("browser", "engine") != "blink":
            return False
        emoji = self.val("render", "emoji_metrics")
        if not isinstance(emoji, dict) or not {"😃", "☺️", "❤️", "🇪🇺"}.issubset(emoji):
            return False
        # The cat + silhouette ZWJ sequence renders as two glyphs on Android.
        if any(
            not isinstance(m, dict) or m.get("canvas") != [40, 0, 38, 30, 8, 30, 8]
            for s, m in emoji.items()
            if s != "🐱\u200d👤"
        ):
            return False
        scripts = self.val("render", "text_scripts")
        return scripts is None or (
            isinstance(scripts, dict)
            and all(
                isinstance(run := scripts.get(f), list) and len(run) == 5 and run[4] == 20 for f in AOSP_TEXT_SCRIPTS
            )
        )

    def _oem_android_text(self) -> bool:
        """The capture's Android canvas probe is not the AOSP class this library draws (an OEM font or fallback)."""
        if self.val("platform", "os_family") != "android":
            return False
        scripts = self.val("render", "text_scripts")
        if isinstance(scripts, dict) and scripts:
            for family, runs in AOSP_TEXT_SCRIPTS.items():
                got = scripts.get(family)
                if not isinstance(got, list) or len(got) < 4:
                    return False
                if tuple(got[:4]) != runs:
                    return True
            return False
        metrics = self.val("render", "text_metrics")
        if not isinstance(metrics, dict):
            return False
        sans = metrics.get("sans-serif")
        if not isinstance(sans, list) or not sans or not isinstance(sans[0], int | float):
            return False
        if not 230 < float(sans[0]) < 245:  # not the 16 px Android probe (a synthetic fixture)
            return False
        deltas = []
        for family, width in AOSP_TEXT_WIDTH.items():
            got = metrics.get(family)
            if not isinstance(got, list) or not got or not isinstance(got[0], int | float):
                return False
            deltas.append(float(got[0]) - width)
        if all(abs(d) < 1e-6 for d in deltas):
            return False
        # The same small shift on every family is the emoji advance, not another Latin font.
        uniform = all(abs(d - deltas[0]) < 1e-4 for d in deltas) and abs(deltas[0]) <= 0.12
        return not uniform

    def _android_class_mismatch(self, parameter: str, source: Any) -> str | None:
        """Why an Android class row cannot be the capture's: this build's Chrome 157+ output is another value."""
        if self.val("platform", "os_family") != "android" and self.env.get("libm") != "bionic":
            return None
        want = ANDROID_CLASS_OUTPUT.get(parameter)
        if want is None or source is None or source == want:
            return None
        # only an earlier generation's: a Chrome 157+ capture with another value stays APPLY, its MISMATCH shown
        major = self._chrome_major()
        return ANDROID_CLASS_REASON if isinstance(major, int) and major < 157 else None

    def _chrome_major(self) -> int | None:
        """The captured Chromium major, from the User-Agent's Chrome/ (Samsung Internet's browser.version is its
        own, 29 on Chromium 136), else browser.version."""
        ua = self.val("platform", "user_agent")
        if isinstance(ua, str) and (m := re.search(r"Chrome/(\d+)", ua)):
            return int(m.group(1))
        ver = self.val("browser", "version")
        if isinstance(ver, str) and ver[:1].isdigit():
            return int(ver.split(".", 1)[0])
        return None

    def _applied_by(self, parameter: str) -> str:
        """The env key (APPLIED_BY) that applies the device class to `parameter`, when the identity has one: CPU
        raster code paths for every Chromium device, a C library for Android's."""
        if self.webkit_session:
            return ""  # WebKit applies its own engine parameters in webkit().
        key = APPLIED_BY.get(parameter, "")
        if key == "default_nan":  # the CPU's, whatever the engine: compared() sets the device's measurement
            return key if self.val("cpu", "nan_sign") == 127 else ""
        foreign = self._foreign_engine() if "browser" in self.docs else None
        if not key or (foreign and foreign[1] != "blink"):  # Safari draws with CoreGraphics; Brave is Blink too
            return ""
        from lds.runtime.browser import emulation

        if key == "fonts":
            return key if "fonts" in self.env else ""  # fonts() ran first: the font set it applies
        ident = {k: self.env[k] for k in ("user_agent", "client_hints", "platform", "libm") if k in self.env}
        env = BrowserEnvironmentConfig.model_validate(ident)
        has = {
            "raster_arch": emulation.raster_arch,
            "libm": lambda e: emulation.libm(e) == "bionic",  # cpu.libm_trig is sin and cos: cr keeps glibc's
            "font_platform": emulation.font_platform,
            "audio_arch": emulation.audio_arch,
        }
        if parameter == "render.emoji_metrics" and emulation.font_platform(env) != "mac":
            return ""  # patch 0033's emoji rules are CoreText's: the other platforms' emoji are this text stack's
        if parameter == "render.dom_rects" and emulation.font_platform(env) not in ("mac", "win"):
            return ""  # compared as the text rows only where CoreText's or DirectWrite's text is plausible here
        return key if has[key](env) else ""

    def fonts(self) -> None:
        self._font_set()
        if not self._font_render():
            self._font_platform()
            self._system_fonts()
        self.compared("fonts")  # after the set: fonts.coverage is compared where a set applies

    def _system_fonts(self) -> None:
        """Patch 0033 (--lds-system-fonts): font: menu, status-bar, small-caption... of a device with Windows'
        text, as its Chrome computed them (collector 1.12.0), else Chrome on Windows' defaults; a family the
        profile's set lacks is not applied (UNSUPPORTED)."""
        env = self.presented()
        if self.webkit_session or emulation.font_platform(env) != "win":
            return
        seen = self.val("fonts", "system_keywords")
        fonts: dict[str, SystemFont] = {}
        for k, f in (seen if isinstance(seen, dict) else {}).items():
            try:
                if k in SYSTEM_FONT_KEYWORDS:
                    fonts[k] = SystemFont(family=f["family"], size=f["size"])
            except (KeyError, TypeError, ValidationError):
                continue
        have = {font_key(f) for f in (self.env.get("fonts") or {}).get("families", [])}
        # Segoe UI: Chrome on Windows names it whatever the set has, as --system-font-family does (system_font_family)
        own = {font_key(f) for f in emulation.SYSTEM_FONT["win"]}
        lacking = sorted({f.family for f in fonts.values() if have and font_key(f.family) not in have | own})
        if lacking:
            self.row("fonts", "fonts.system_font_sizes", seen, plan="UNSUPPORTED",
                     reason=f"the profile's font set has no {', '.join(lacking)}: the page sees Chrome on Windows' "
                            "defaults (Segoe UI 12px)",
                     alternative="upload the font file to the font library")  # fmt: skip
        elif fonts:
            self.env["system_fonts"] = {k: f.model_dump() for k, f in fonts.items()}
            self.row("fonts", "fonts.system_font_sizes", seen, system_fonts_view(fonts), key="system_fonts",
                     reason=SYSTEM_FONTS_REASON)  # fmt: skip
        else:
            why = f"{SYSTEM_FONTS_REASON}; not captured (collector 1.12.0): Chrome on Windows' defaults"
            self.row("fonts", "fonts.system_font_sizes", None, system_fonts_view(emulation.WINDOWS_SYSTEM_FONTS),
                     key="system_fonts", reason=why)  # fmt: skip

    def _preset(self) -> list[str] | None:
        """The platform's preset (fonts.source "preset": lds.services.font_presets) where it is a family list;
        Android's is its release's fonts.xml (_android_fonts)."""
        from lds.services.font_presets import IDENTITY_PRESET, PRESETS

        pdoc = self.docs.get("platform")
        wanted = IDENTITY_PRESET.get((os_name(pdoc) if pdoc else None) or "")
        if self.cfg.fonts.source != "preset" or wanted is None:
            return None
        return next((list(p["families"]) for p in PRESETS if p["id"] == wanted), None)

    def _font_render(self) -> bool:
        """System text rendering: this host's native stack where the engine has one, said in the
        row; False keeps LDS's portable stack (an UNSUPPORTED row when system was asked for)."""
        if self.cfg.fonts.rendering != "system":
            return False
        osn = self.host.host_os
        features = self.host.webkit_features if self.webkit_session else self.host.features
        engine = "WebKit" if self.webkit_session else "Chromium build"
        native = osn == "linux" or (self.webkit_session and osn == "macos")  # FreeType's own; the Cocoa port's CoreText
        stack = SYSTEM_TEXT.get(osn, f"this {osn} host's")
        if not native and "font_render_system" not in features:
            why = f"this {engine} has no switch for {stack} (build feature font_render_system): the session keeps "
            self.row("fonts", "fonts.rendering", None, "system", plan="UNSUPPORTED", reason=why + "LDS's portable "
                     "text stack", alternative="an LDS build with font_render_system")  # fmt: skip
            return False
        self.env["font_render"] = "system"
        why = f"this host's native text stack: {stack}" + ("" if native else " (--lds-font-render=system)")
        if self.webkit_session:  # the WebKit runner (LDS_FONT_RENDER): webkit() keeps an INFO row as it is
            self.row("fonts", "fonts.rendering", None, "system", plan="INFO", reason=why)
            self.rows[-1][0].mechanism = OWN if native else PATCHED
        else:
            self.row("fonts", "fonts.rendering", None, "system", key="font_render", reason=why)
        # win-0033's system text: DirectWrite draws a font only under its own names, so the set's aliases and
        # substitutes (a family drawn by another's file) find no font there
        aliases = (self.env.get("fonts") or {}).get("aliases") or {}
        if aliases and not native and not self.webkit_session:
            pairs = ", ".join(f"{a} -> {t}" for a, t in sorted(aliases.items()))
            self.row("fonts", "fonts.aliases", None, sorted(aliases), plan="UNSUPPORTED",
                     reason=f"{stack} draws a font only under its own names: these families of the set find none in "
                     f"system text ({pairs})",
                     alternative="fonts.rendering portable, or the families' own files")  # fmt: skip
        return True

    def _library_fonts(self, pdoc: DeviceSnapshotDoc | None) -> bool:
        """A session of a device of another OS than this host's (not Android's fonts.xml): its font set takes the font
        library's files alone (FontSet.library_only); a WebKit session too where the library has fonts, but on the
        Cocoa port, which takes its families by name (a Mac's Safari on a Windows host draws Windows' own
        Times New Roman, Arial, Georgia, Verdana with their Armenian, where Linux draws the Mac's files); without a
        library a WebKit session keeps this host's fonts (its text draws in their most similar families)."""
        dev = os_name(pdoc) if pdoc is not None else None
        if self.webkit_session and (self._cocoa_fonts() or not self.host.library_families):
            return False
        return dev not in (None, "android", self.host.host_os)

    def _coverage_fallback(self, chosen: list[str], library_only: bool = False) -> list[str]:
        """Installed fonts (`library_only`: the library's) for the scripts (and the colour emoji) the capture draws
        and the chosen families do not: the device's fallback fonts its candidate list did not name (a desktop's Noto,
        a Mac's script fonts). The profile's fontconfig accepts them for fallback only, hidden under their own names
        (patch 0037: not matched nor listed by name), so fonts.coverage is the device's and the family list the
        captured one."""
        cov = self.val("fonts", "coverage")
        hidden = self.webkit_session or {"hidden_substitutes", "hidden_substitutes_listed"} <= self.host.features
        if not isinstance(cov, dict) or not hidden:
            return []
        keys, out = {font_key(f) for f in chosen}, []
        # the scripts the capture does not draw, and what each installed family draws: a fallback adds none of them
        # where another family can (a Mac's STSong draws Tibetan and Han: a device without Han gained it)
        lacks = {s for s, v in cov.items() if v is False} | (set() if cov.get("emoji") == "color" else {"emoji_color"})
        draws: dict[str, set[str]] = {}
        scripts = self.host.library_scripts if library_only else self.host.script_fonts
        for script, families in scripts.items():
            for f in families:
                draws.setdefault(font_key(f), set()).add(script)
        for script, families in scripts.items():
            drawn = cov.get("emoji") == "color" if script == "emoji_color" else cov.get(script) is True
            if drawn and families and not any(font_key(f) in keys for f in families):
                pick = next((f for f in families if not draws[font_key(f)] & lacks), families[0])
                out.append(pick)
                keys.add(font_key(pick))
        return sorted(out)

    def _font_set(self) -> None:
        source = self.val("fonts", "families")
        pdoc = self.docs.get("platform")
        custom = self.cfg.fonts.families or self._preset()
        if self.cfg.fonts.source == "host" and not self.cfg.fonts.families:  # offered only on the platform's host
            self.row("fonts", "fonts.families", source, "host", plan="INFO",
                     reason=HOST_DIMENSION.format(what="system fonts, no closed set"))  # fmt: skip
            return
        if not custom and pdoc is not None and os_name(pdoc) == "android":
            self._android_fonts(source, pdoc)
            return
        wanted = [f for f in custom or source or [] if isinstance(f, str)]
        listed = self.val("fonts", "method") == "local_font_access" and not custom
        if listed and wanted:  # the system's list leaves out names that work: the probe beside it, else its OS's own
            from lds.services.font_presets import usable_names  # not at the top: it imports lds.devicelab

            named = self.val("fonts", "by_name")
            wanted = (
                sorted({*wanted, *(f for f in named if isinstance(f, str))})
                if isinstance(named, list)
                else usable_names(os_name(pdoc) if pdoc else None, str(pdoc.value("platform", "os_version") or "")
                                  if pdoc else None, wanted)
            )  # fmt: skip
        if not wanted:
            self.row("fonts", "fonts.families", source, plan="NOT_REQUESTED", reason="not captured")
            return
        if not self._closed_fonts():
            self.row(
                "fonts",
                "fonts.families",
                source,
                plan="UNSUPPORTED",
                reason=f"per-profile font sets use fontconfig, which this {self.host.host_os} host's "
                f"{'WebKit' if self.webkit_session else 'Chromium build'} has not",
            )
            return
        # a device of another OS than this host's: the font library's files alone, its substitutes and fallback too, so
        # text is the same on every host with that library (else Times takes a Windows host's Times New Roman, Linux's
        # Liberation Serif)
        only = self._library_fonts(pdoc)
        installed = {f.casefold(): f for f in (self.host.library_families if only else self.host.font_families)}
        have = sorted({installed[f.casefold()] for f in wanted if f.casefold() in installed})
        have = [f for f in have if env_error("fonts", {"families": [f]}) is None]
        from lds.services.font_presets import similar_substitutions  # not at the top: it imports lds.devicelab

        # a missing core family (Helvetica, Times, Courier, Arial...) renders in its metric-compatible open family,
        # as fontconfig's 30-metric-aliases.conf picks it, not in whichever font of the set sorts first: a set of
        # script fonts only (an iPhone's Noto Sans Adlam, Myanmar...) would draw Latin text as empty boxes; every
        # other missing family in the most similar installed family of its kind, so a page measures it as present
        # , each one named
        chosen = {} if self._cocoa_fonts() else similar_substitutions(wanted, set(installed.values()))
        subs = {f: t for f, (t, _how) in chosen.items()}
        if self._cocoa_fonts():  # mac/0038: a name the device's CoreText answers with another family ("Kefa")
            from lds.services.font_presets import CORETEXT_NAMES

            wanted_keys = {f.casefold() for f in wanted} - set(installed)
            subs = {n: installed[t.casefold()] for n, t in CORETEXT_NAMES.items()
                    if n.casefold() in wanted_keys and t.casefold() in installed}  # fmt: skip
        from lds.services.font_presets import CORE_FONTS, core_font_gap, core_fonts_issue

        # host-aware: what a canvas font check finds of a Windows or Mac device's core fonts on these fonts
        osn = os_name(pdoc) if pdoc is not None else None
        gap = core_font_gap(osn, wanted, set(installed.values())) if osn in CORE_FONTS else []
        if gap and not self._cocoa_fonts():
            msg, hint = core_fonts_issue(osn, gap, LIBRARY_ONLY if only else "this host")  # type: ignore[arg-type]
            self.issues.add("warning", "apply", "core_fonts", msg, hint, "fonts", "fonts.families")
        apple = pdoc is not None and os_name(pdoc) in ("macos", "ios")
        cocoa = self._cocoa_fonts()  # Cocoa's own system font names, and no aliases there
        cocoa_alternates: list[str] = []  # families the Cocoa port draws in its own substitute (SAFARI_ALTERNATES)
        system = installed.get(APPLE_SYSTEM_FONT.casefold()) if apple and not cocoa else None
        blink = self.val("browser", "engine") != "webkit" and not self.webkit_session
        mac_chrome = pdoc is not None and os_name(pdoc) == "macos" and blink and not cocoa
        mac_safari = pdoc is not None and os_name(pdoc) == "macos" and not blink and not cocoa and self.webkit_session
        walks = (mac_chrome and "coretext_cascade" in self.host.features) or (
            mac_safari and "coretext_text" in self.host.webkit_features  # WebKit 0084's fallback walks them too
        )
        if walks and not custom:  # patch 0111's faces, as on a Mac
            # A probed name missing on this Mac must not become visible through another release's cascade.
            candidates = self.val("fonts", "candidates")
            probed = listed or (isinstance(candidates, int) and candidates >= 554)
            names = MAC_UNPROBED_CASCADE if probed else MAC_CASCADE_FAMILIES
            cascade = (installed[f.casefold()] for f in names if f.casefold() in installed)
            have = sorted({*have, *cascade})
        if system and mac_safari and "coretext_system_font_family" in self.host.webkit_features:
            have = sorted({*have, system})  # Safari finds "System Font" by name: WebKit 0099, Helvetica's fallback
        stock = mac_stock_families(pdoc) if not custom else []
        have = sorted({*have, *(installed[f.casefold()] for f in stock if f.casefold() in installed)})
        if pdoc is not None and os_name(pdoc) == "ios" and not cocoa:  # names an iPhone draws in another of its own
            for name, target in IOS_FONT_NAMES.items():
                if name.casefold() in {f.casefold() for f in wanted} and target.casefold() in installed:
                    subs[name] = installed[target.casefold()]  # not the Mac's file of that name: an iPhone has none
                    have = [f for f in have if f.casefold() != name.casefold()]
        if system:  # SF draws a Mac's or an iPhone's system font names; its own name stays hidden (fontconfig_hidden)
            for alias in APPLE_SYSTEM_ALIASES["webkit" if self.val("browser", "engine") == "webkit" else "blink"]:
                if alias.casefold() not in installed:
                    subs.setdefault(alias, system)
        if apple and not blink:  # Safari's own substitutes for Windows' Chinese families (WebKit's Cocoa FontCache)
            for name, target in SAFARI_ALTERNATES.items():
                if name in wanted and name.casefold() not in installed:
                    if cocoa and target.casefold() in installed:  # the Cocoa port draws it in the target itself
                        have = sorted({*have, installed[target.casefold()]})
                        subs.pop(name, None)
                        cocoa_alternates.append(name)
                    elif not cocoa and (drawn := installed.get(target.casefold()) or subs.get(target)):
                        subs[name] = drawn
        drawn_as = {*subs, *cocoa_alternates}
        missing = sorted(f for f in wanted if f.casefold() not in installed and f not in drawn_as)
        if self.val("fonts", "complete") is not True and not custom:
            self.row(
                "fonts",
                "fonts.complete",
                self.val("fonts", "complete"),
                plan="INFO",
                reason=f"the capture probed {self.val('fonts', 'candidates') or '?'} candidate families; the "
                "device may have more fonts",
            )
        where = LIBRARY_ONLY if only else "this host"
        if missing:
            self.row(
                "fonts",
                "fonts.missing",
                missing,
                plan="UNSUPPORTED",
                reason=f"not installed on {where}",
                alternative="upload the font file to the font library" + (LIBRARY_FETCH if only else ""),
            )
        exact = self._font_files()
        if not have and not subs:
            self.row(
                "fonts",
                "fonts.families",
                source,
                plan="UNSUPPORTED",
                reason=f"none of the families is on {where}; a browser without fonts renders nothing",
                alternative="upload the font files to the font library" + (LIBRARY_FETCH if only else ""),
            )
            return
        named = {font_key(f) for f in have}
        faces = [f for f in exact if font_key(f.family) in named]
        # CoreText's hidden faces (MAC_HIDDEN_FACES) where the build draws them and no page can name them; iOS has them
        # too: an iPhone's New York, SF Rounded, SF Mono, .SF Arabic and .PingFang UI measure as a Mac's
        ios = pdoc is not None and os_name(pdoc) == "ios" and self.webkit_session and not cocoa
        ios = ios and {"coretext_text", "coretext_ios"} <= self.host.webkit_features
        build = self.host.webkit_features if mac_safari or ios else self.host.features
        hidden = [installed[f.casefold()] for f in MAC_HIDDEN_FACES if f.casefold() in installed]
        hidden = hidden if (walks or ios) and not custom and "coretext_hidden" in build else []
        if hidden and "coretext_pingfang_ui" in build and MAC_PINGFANG_UI.casefold() in installed:
            hidden.append(installed[MAC_PINGFANG_UI.casefold()])
        if hidden and (mac_safari or ios):  # Safari's ui-rounded and ui-monospace (webkit.APPLE_DESIGN_FAMILIES)
            hidden += [installed[f.casefold()] for f in MAC_SAFARI_DESIGN_FACES if f.casefold() in installed]
        cascade_only: list[str] = []
        if hidden and ios:  # the fallback faces the capture page asks for by no name: not known to answer to theirs
            keys = {font_key(f) for f in [*have, *subs]}
            names = [f for f in emulation.coretext_names()["unprobed"] if f.startswith("Noto ")]
            names = [f for f in (*names, *IOS_CASCADE) if font_key(f) not in keys]
            cascade_only = [installed[f.casefold()] for f in names if f.casefold() in installed]
        fallback = self._coverage_fallback([*have, *subs.values(), *cascade_only], only)
        fallback = sorted({*fallback, *cascade_only})
        if hidden and ("coretext_cjk_language" if mac_safari or ios else "coretext_pingfang_regions") in build:
            hidden += [installed[f.casefold()] for f in MAC_PINGFANG_UI_REGIONS if f.casefold() in installed]
        # The device probe finds script and symbol fonts by local() even when its text falls back for every
        # glyph. Keep the same regular face available under the captured name as under the CSS family alias.
        local_aliases = []
        exclusions = []
        if not self.webkit_session and not custom and self.val("fonts", "method") == "probe":
            from lds.services.font_presets import LATIN_KINDS, windows_suffix_exclusions

            candidates = self.val("fonts", "candidates")
            if osn == "windows" and isinstance(candidates, int) and candidates >= 595:
                exclusions = windows_suffix_exclusions(wanted)
            local_aliases = [n for n, (_, kind) in chosen.items() if kind not in LATIN_KINDS and kind != "metric"]
        own_list = {f.casefold() for f in source or [] if isinstance(f, str)}
        beyond = [f for f in have if f.casefold() not in own_list] if listed else None
        self.env["fonts"] = FontSet(
            families=sorted([*have, *subs, *hidden]),
            unlisted=beyond,
            aliases=subs,
            local_aliases=local_aliases,
            windows_suffix_exclusions=exclusions,
            faces=faces,
            fallback=fallback,
            library_only=only,
        ).model_dump()
        reason = f"the families on {where}" if missing or chosen else f"all families are on {where}"
        if custom and not self.cfg.fonts.families:
            reason = f"the platform's preset (lds.services.font_presets): {reason}"
        metric = {f: t for f, (t, how) in chosen.items() if how == "metric"}
        similar = {f: f"{t} ({how})" for f, (t, how) in chosen.items() if how != "metric"}
        if metric:
            reason += "; metric-compatible substitutes, not the device's glyphs: " + ", ".join(
                f"{f} → {t}" for f, t in sorted(metric.items())
            )
        if similar:
            reason += "; rendered through the most similar installed family of its kind, not the device's "
            reason += "design: " + ", ".join(f"{f} → {t}" for f, t in sorted(similar.items()))
        if faces:
            pinned = len({font_key(f.family) for f in faces})
            reason += (
                f"; {pinned} of them only with the device's {len(faces)} faces the font library has byte for byte "
                "(by PostScript name and file), not their other faces here"
            )
        # the system font's aliases are CSS names no capture lists (BlinkMacSystemFont, -apple-system): not compared
        unlisted = {a for names in APPLE_SYSTEM_ALIASES.values() for a in names if a not in wanted}
        # no capture's probe names them (SF's own family: WebKit 0099)
        unlisted |= {f for f in [*MAC_CASCADE_FAMILIES, *stock, APPLE_SYSTEM_FONT] if f not in wanted}
        requested = sorted({*have, *subs} - unlisted)
        if not self.webkit_session and listed:
            # queryLocalFonts lists files. With only hidden substitutes it returns an empty list and the
            # collector switches to a candidate probe, which cannot verify the device's enumeration.
            files = sorted(f for f in have if f.casefold() in own_list)
            if not files:
                self.row(
                    "fonts",
                    "fonts.families",
                    source,
                    plan="UNSUPPORTED",
                    reason=f"Local Font Access cannot enumerate any captured family on {where}. The set has only "
                    f"rendering aliases for these families. A fallback probe cannot verify the file list. {reason}",
                    alternative="upload the device's font files to the font library",
                )
                return
            if files != requested:
                requested = files
                reason += "; Local Font Access lists only the installed families, excluding rendering aliases"
        self.row("fonts", "fonts.families", source, requested, key="fonts", reason=reason)
        named = self.val("fonts", "by_name")
        if listed and isinstance(named, list) and not self.webkit_session:
            found = {f.casefold() for f in [*have, *subs]}
            self.row("fonts", "fonts.by_name", named, [f for f in named if f.casefold() in found], key="fonts",
                     reason="the names a page can use, which the system's own list leaves out in part")  # fmt: skip

    def _closed_fonts(self) -> bool:
        """Whether this host's engine for the session takes the profile's font set: on Linux, else as HostInfo says;
        the Cocoa WebKit by family name (mac/0012's LDS_FONT_FAMILIES, no fontconfig: _cocoa_fonts)."""
        engine = self.host.webkit_fontconfig if self.webkit_session else self.host.chromium_fontconfig
        return self.host.host_os == "linux" or engine or self._cocoa_fonts()

    def _cocoa_fonts(self) -> bool:
        """A WebKit session on macOS: a closed set of the families this Mac has, by name; no alias or substitute."""
        return self.webkit_session and self.host.host_os == "macos" and not self.host.webkit_fontconfig

    def _android_fonts(self, source: Any, pdoc: DeviceSnapshotDoc) -> None:
        """The device release's fonts.xml over the font files this host has."""
        from lds.runtime.browser import android_fonts

        release = android_fonts.release_for(str(pdoc.value("platform", "os_version") or ""),
                                            str(pdoc.value("platform", "model") or ""))  # fmt: skip
        af = self.host.android_fonts.get(release)
        if not self._closed_fonts() or af is None or not af.names:
            refused = ", so the session does not start, not to show this host's fonts" if self._closed_fonts() else ""
            self.row(
                "fonts",
                "fonts.families",
                source,
                plan="UNSUPPORTED",
                reason=f"Android {release}'s fonts.xml needs its font files on this host: none is in the font "
                f"library or this host's font directories (LDS ships no fonts){refused}",
                alternative=ANDROID_FILES,
            )
            return
        probe = None
        candidates = self.val("fonts", "candidates")
        if (
            self.cfg.fonts.source == "device"
            and self.val("fonts", "method") == "probe"
            and isinstance(candidates, int)
            and candidates >= 554
            and isinstance(source, list)
            and source
        ):
            known = android_fonts.PROBED_NOTO | android_fonts.PROBED_WEIGHTS
            found = {n for n in source if isinstance(n, str) and n in known}
            # families lists what local() finds too: only the text's metrics tell that CSS knows the name
            metrics = self.val("fonts", "metrics")
            by_css = metrics.get("families") if isinstance(metrics, dict) else None
            if isinstance(by_css, dict) and by_css.get("Arial"):  # Arial is sans-serif in every fonts.xml
                found |= {n for n in android_fonts.VENDOR_ALIASES if by_css.get(n) == by_css["Arial"]}
            probe = sorted(found)
            af = android_fonts.for_probe(af, probe)
        emoji_3d = self._android_emoji_3d()
        self.missing_emoji_3d = emoji_3d and self.host.font_hashes.get(open_fonts.emoji_3d_sha256()) != ANDROID_EMOJI_3D
        fs = FontSet(families=af.families, aliases=af.aliases, android=release, android_probe=probe,
                     android_emoji_3d=emoji_3d and not self.missing_emoji_3d)  # fmt: skip
        self.env["fonts"] = fs.model_dump()
        files = len({path for path, _ in af.faces})
        self.row(
            "fonts",
            "fonts.families",
            source,
            fs.families,
            key="fonts",
            reason=f"Android {release}'s fonts.xml: its family names and aliases, its fallback chains by language, "
            f"over the {files} font files this host has for it, each under the full and PostScript names (local()) of "
            "the file that release installs; no other font of this host"
            + ("; Noto full names and weight aliases follow the device probe" if probe is not None else "")
            + ("; Noto 3D Emoji fallback matched by the device's emoji measurements" if fs.android_emoji_3d else ""),
        )
        if af.missing:
            self.row(
                "fonts",
                "fonts.missing_files",
                af.missing,
                plan="UNSUPPORTED",
                reason="fonts.xml names them, but neither the font library nor this host's font directories have "
                "them (or a face of their family): what they draw falls back as on a device without them",
                alternative=ANDROID_FILES,
            )

    def _font_files(self) -> list[FontFace]:
        """The device's font files (the capture's SHA-256 of each, Local Font Access) against the font library; the
        faces it has byte for byte, which the font set pins."""
        faces = [f for f in self.val("fonts", "faces") or [] if isinstance(f, dict) and f.get("sha256")]
        if not faces:
            return []
        have = self.host.font_hashes
        same = sorted({str(f.get("postscript_name") or f.get("family")) for f in faces if f["sha256"] in have})
        named = {font_key(n) for n in self.host.font_families}
        other = sorted(
            {
                str(f.get("postscript_name") or f.get("family"))
                for f in faces
                if f["sha256"] not in have and font_key(str(f.get("family") or "")) in named
            }
        )
        self.row(
            "fonts",
            "fonts.files",
            len(faces),
            len(same),
            plan="INFO",
            reason=f"{len(same)} of the device's {len(faces)} font faces are in the font library byte for byte "
            "(SHA-256)",
        )
        if other:
            self.row(
                "fonts",
                "fonts.files_differ",
                other,
                plan="INFO",
                reason="the family is installed here, but not the device's file: another version or a substitute, "
                "whose glyphs and metrics may differ",
                alternative="upload the device's own font files to the font library",
            )
        exact = []
        for f in faces:
            if f["sha256"] in have:
                face = {k: f.get(k) for k in ("family", "postscript_name", "sha256")}
                with contextlib.suppress(ValidationError):
                    exact.append(FontFace.model_validate(face))
        return exact

    def _font_platform(self) -> None:
        """Text parameters and metric rules of the identity's OS (patch 0033)."""
        from lds.runtime.browser import emulation

        foreign = self._foreign_engine() if "browser" in self.docs else None
        if foreign and foreign[1] != "blink":
            return  # Safari's text is CoreText's: WebKit sessions have their own rows
        ident = {k: self.env[k] for k in ("user_agent", "client_hints", "platform") if k in self.env}
        platform = emulation.font_platform(BrowserEnvironmentConfig.model_validate(ident))
        if platform:
            self.row(
                "fonts",
                "fonts.platform",
                platform,
                platform,
                key="font_platform",
                reason=emulation.FONT_PLATFORM_TEXT[platform],
            )

    def performance(self, target: DeviceSnapshotDoc | None, target_id: str, calibrated: bool = True) -> None:
        """`calibrated`: the profile's stored calibration may apply. It is a Chromium DevTools rate, never used on
        WebKit, whose session calibrates its own cgroup quota."""
        perf = self.p.performance_settings
        cal = perf.calibration if calibrated else None
        if cal is not None and (cal.host != self.host.key or cal.target_snapshot_id != target_id):
            cal = None  # measured on another host/build or against another target: not this profile's rate
        for cat in perf.categories:
            if cat == "gpu":
                self._gpu_throttling(perf, target)
            elif cat == "audio":
                self.row(
                    "performance",
                    f"throttling.{cat}",
                    None,
                    plan="UNSUPPORTED",
                    reason="CPU throttling (patch 0070) slows the JavaScript threads; audio renders on its own thread",
                    alternative=ON_DEVICE,
                )
        if perf.mode == "off":
            self.row("performance", "cpu_throttling_rate", None, plan="NOT_REQUESTED", reason="throttling is off")
        elif perf.mode == "manual":
            self.setenv("performance", "cpu_throttling_rate", "cpu_throttling_rate", None, perf.cpu_rate)
        elif target is None:
            return  # the missing target is an error issue
        elif not control_medians(target.benchmarks):
            self.row(
                "performance",
                "cpu_throttling_rate",
                None,
                plan="UNSUPPORTED",
                reason="the target snapshot has no control-set benchmarks",
                alternative="run the benchmarks on the device",
            )
        else:
            if cal is not None and cal.status == "unsupported":
                self.row(
                    "performance",
                    "cpu_throttling_rate",
                    None,
                    plan="UNSUPPORTED",
                    reason="the target is faster than this host; LDS cannot accelerate",
                    alternative=ON_DEVICE,
                )
            elif cal is not None:
                self.setenv(
                    "performance",
                    "cpu_throttling_rate",
                    "cpu_throttling_rate",
                    None,
                    cal.rate,
                    reason=f"calibrated: {cal.status}, error {cal.error:.0%}",
                )
            else:
                self.setenv(
                    "performance",
                    "cpu_throttling_rate",
                    "cpu_throttling_rate",
                    None,
                    1.0,
                    reason="not calibrated against this target on this host yet: the session calibrates",
                )

    def _gpu_throttling(self, perf: Any, target: DeviceSnapshotDoc | None) -> None:
        """The GPU's speed: the GPU process under a cgroup quota (gpu_throttling_rate) the session
        calibrates on the GPU benchmarks against the target device's (relative) or sets to the profile's rate."""
        from lds.platform.linux import cgroup

        goal = control_medians(target.benchmarks, names=GPU_SET) if target else {}
        if perf.mode == "off":
            return
        if not self.host.cpu_quota:
            why = f"{self.host.cpu_quota_reason or cgroup.NEEDS}: the GPU process's quota (cgroup cpu.max)"
            self.row("performance", "throttling.gpu", None, plan="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
        elif perf.mode == "manual":
            self.setenv("performance", "throttling.gpu", "gpu_throttling_rate", None, perf.cpu_rate,
                        reason="the GPU process under a cgroup quota at the profile's rate")  # fmt: skip
        elif not goal:
            why = "the target snapshot has no GPU benchmarks"
            self.row("performance", "throttling.gpu", None, plan="UNSUPPORTED", reason=why,
                     alternative="run the benchmarks on the device")  # fmt: skip
        else:
            why = "the GPU process under a cgroup quota (cpu.max), calibrated by the session on the GPU benchmarks"
            self.setenv("performance", "throttling.gpu", "gpu_throttling_rate", goal, 1.0, reason=why)

    def mechanisms(self, env: BrowserEnvironmentConfig) -> BrowserEnvironmentConfig:
        """Sets each row's mechanism. A value this build or host has no mechanism for (e.g. device_memory on a
        build without that LDS patch feature) is taken out of the env and its rows become UNSUPPORTED."""
        build = self.host.build
        ctx = Context(
            runtime="chromium",
            isolation="process",
            build_version=build["version"] if build else None,
            build_patch={"features": sorted(self.host.features), "blink_features": (build or {}).get("blink_features")},
            gpu_baseline=self.host.webgl_host,  # where WebGL auto renders (SwiftShader without a GPU)
            host=self.host.host_os,
            pulseaudio_available=self.host.pulseaudio,
        )
        status = _param_status(env, ctx)  # the mechanism names consistency.validate reports for the session
        fallback = {"mobile": status.get("viewport", ""), "max_touch_points": status.get("touch", "")}
        fallback |= {f"{k}_size": status.get(k, "") for k in ("screen_avail", "window")}  # a size without its place
        fallback["window_frame"] = status.get("window", "")  # a frameless capture's page in its OS's frame (LD8)
        class_keys = ("speech_voices", "webauthn", "display_color", "scrollbars", "xr_modes", "media_caps",
                      "barcode_formats", "screen_avail", "keyboard_layout", "touch_input",
                      "cpu_performance")  # fmt: skip
        fallback |= {f"{k}_class": status.get(k, "") for k in class_keys}  # a class's value
        unverified = (build or {}).get("unverified")  # why LDS does not trust the build's lds-build.json
        drop: dict[str, Any] = {}
        for row, key in self.rows:
            mechanism = status.get(key) or fallback.get(key, "")
            if row.plan == "APPLY" and mechanism in (UNSUPPORTED, UNAVAILABLE):
                row.plan, row.alternative = "UNSUPPORTED", BUILD_ALT
                row.reason = (
                    f"this Chromium build lacks the verified LDS patch feature {key}: the browser reports the real "
                    "value" + (f" ({unverified})" if unverified else "")
                    if mechanism == UNSUPPORTED
                    else f"{key} is unavailable on this host"
                )
                if key in BrowserEnvironmentConfig.model_fields:  # api_platform, api_answers: not env fields
                    drop[key] = BrowserEnvironmentConfig.model_fields[key].get_default(call_default_factory=True)
            if row.plan == "APPLY" and (key or not row.mechanism):  # a row without an env key keeps its planned one
                row.mechanism = mechanism
                row.accuracy = self.accuracy(key, mechanism, row.parameter)
            elif row.plan == "UNSUPPORTED":
                row.mechanism = UNSUPPORTED
        return env.model_copy(update=drop)

    def accuracy(self, key: str, mechanism: str, parameter: str = "") -> Accuracy | None:
        """The row's accuracy under this profile's GPU identity and noise modes (lds.services.accuracy)."""
        mode = self.identity() if key == "webgl_identity" else None
        noise_on = "profile" if noised_surfaces(self.cfg) else "device"
        return accuracy.of(key, mechanism, identity=mode, noise=noise_on, parameter=parameter)

    def microphone(self) -> None:
        """The microphone (audio.input), whatever the adapters: Sessions.create applies it, a WebKit session's capture
        list too (environment.audio_input)."""
        mode = self.cfg.audio.input
        if mode != "file":
            self.env["audio_input"] = mode
        devices = self.val("capabilities", "media_devices")
        has = isinstance(devices, list) and any(isinstance(d, dict) and d.get("kind") == "audioinput" for d in devices)
        why = MIC_REASON[mode] if has else "the device listed no microphone: the session has none of LDS's"
        if has and mode == "live" and self.webkit_session and "audio_live" not in self.host.webkit_features:
            why += "; this WebKit lacks 0063 (audio_live): a WAV source plays as a file, another stays silent"
        self.row("audio", "audio.input", "microphone" if has else None, mode, plan="INFO", reason=why)
        # the session's microphones: the device's channels and echo modes (patch 0098; Device Lab sets them)
        mic = microphone_view(self.val("capabilities", "microphone_modes"))
        if has and mode != "none" and not self.webkit_session and mic is not None:
            self.row("audio", "capabilities.microphone_modes", mic, mic, key="microphone_modes",
                     reason=MIC_MODES_REASON)  # fmt: skip

    def webkit(self) -> None:
        """A WebKit session (a verify on WebKitGTK, then the interactive runner) instead of mechanisms(): a row the
        WebKit runner applies gets its mechanism, the rest of the plan is UNSUPPORTED, so this plan says what the
        session report will; the device's screen, window and Safari event surface come from engines.device_plan."""
        from lds.devicelab import engines, tls, webrtc  # engines imports this module
        from lds.runtime import tls_proxy
        from lds.runtime.tls_proxy.profiles import header_order_for, impersonate_for

        unthrottled = engines.no_quota(self.host.cpu_quota_reason)  # this host's cause, e.g. the undelegated cgroup
        features = self.host.webkit_features
        platform = {"macos": "darwin", "windows": "win32"}.get(self.host.host_os, self.host.host_os)
        for row, key in self.rows:
            how = (
                engines.applies(row.parameter, key, row.requested, features, platform=platform)
                if row.plan == "APPLY"
                else None
            )
            if key == "cpu_throttling_rate" and not self.host.cpu_quota:
                how = None  # its OS quota needs a cgroup systemd delegates to LDS (Delegate=yes)
            if how:
                keep = row.reason if key == "webgl" else ""  # gpu.backend: why SwiftShader or this host's GPU
                row.mechanism, row.reason = how, engines.plan_reason(key, how, keep, row.parameter)
                row.accuracy = self.accuracy(key, how, row.parameter)
            elif row.plan in ("APPLY", "UNSUPPORTED"):
                if row.plan == "APPLY":
                    throttle = key == "cpu_throttling_rate"
                    row.reason = unthrottled if throttle else engines.not_applied(key, row.parameter)
                if row.parameter in engines.WEBKIT_REASON:  # Chromium's reason, said for WebKit
                    row.reason = engines.WEBKIT_REASON[row.parameter] if self.host.cpu_quota else unthrottled
                if row.parameter == "fonts.families":  # no device family here: what the session renders with
                    row.reason += f"; {engines.FALLBACK_FONTS}"
                row.plan, row.mechanism, row.alternative = "UNSUPPORTED", UNSUPPORTED, ON_DEVICE
            if how and key in engines.CLASS_KEYS and how != OWN:
                row.accuracy = "class"
        # the device's screen, window and Safari event surface (engines.device_plan) instead of display's INFO rows;
        # the WebKit engine's surface, applied whatever the adapters (as webkit_surface's), so listed whatever they are
        device = engines.device_plan(self.docs, self.env)
        told = {f"display.{n}" for n in ("avail_width", "avail_height", "outer_width", "outer_height", "color_gamut",
                                         "dynamic_range", "orientation")}  # fmt: skip
        told |= {parameter for _a, parameter, *_ in device}  # e.g. the codec rows: applied, no longer only compared
        self.rows = [(r, k) for r, k in self.rows if r.parameter not in told]
        for adapter, parameter, source, want, key, acc, why in device:
            how = engines.applies(parameter, key, want, features) or UNSUPPORTED
            if how == UNSUPPORTED:  # an optional patch the library lacks (engines.FEATURE_KEYS, Safari's API set)
                lacks = engines.not_applied(key, parameter)
                why = f"{lacks}; {why}" if key == "safari_api" else lacks
                self.row(adapter, parameter, source, want, "UNSUPPORTED", key=key, reason=why, alternative=ON_DEVICE)
            else:
                self.row(adapter, parameter, source, want, key=key, reason=engines.plan_reason(key, how, why))
            self.rows[-1][0].mechanism = how
            self.rows[-1][0].accuracy = acc if how != UNSUPPORTED else None  # derived: class, not bit_exact
        # the device cameras' controls (capture pages 6, 7): Safari's, WebKit 0079's LDS_CAPTURE_LIST "controls"
        cams = self.docs.get("capabilities")
        photos = camera_photos(*(cams.value("capabilities", n) for n in ("camera_modes", "camera_default"))) if cams \
            else {}  # fmt: skip
        if want := {k: x for k, state in photos.items() if (x := webkit_photo(state))}:
            if how := engines.applies("capabilities.camera_photo", "camera_photo", want, features):
                self.row("browser", "capabilities.camera_photo", photos, want, key="camera_photo",
                         reason=engines.plan_reason("camera_photo", how, CAMERA_PHOTO_REASON))  # fmt: skip
            else:
                self.row("browser", "capabilities.camera_photo", photos, want, "UNSUPPORTED", key="camera_photo",
                         reason=engines.not_applied("camera_photo"), alternative=ON_DEVICE)  # fmt: skip
            self.rows[-1][0].mechanism = how or UNSUPPORTED
        # the cameras' modes and each request's answer (capture page 6), as a Chromium session's rows: WebKit 0062's
        # LDS_CAPTURE_LIST formats, judged from the session's capture page
        cam_modes, first = (cams.value("capabilities", n) for n in ("camera_modes", "camera_default")) if cams \
            else (None, None)  # fmt: skip
        if modes := camera_modes(cam_modes, self.val("platform", "os_family"), first):
            listed = {k: m["modes"] for k, m in modes.items()}
            for parameter, want, why in (("capabilities.camera_modes", listed, CAMERA_MODES_REASON),
                                         ("capabilities.camera_answers", camera_answers(cam_modes, first),
                                          CAMERA_ANSWERS_REASON)):  # fmt: skip
                if want is None:
                    continue
                if how := engines.applies(parameter, "camera_modes", want, features):
                    self.row("browser", parameter, want, want, key="camera_modes",
                             reason=engines.plan_reason("camera_modes", how, why))  # fmt: skip
                else:
                    self.row("browser", parameter, want, want, "UNSUPPORTED", key="camera_modes",
                             reason=engines.not_applied("camera_modes"), alternative=ON_DEVICE)  # fmt: skip
                self.rows[-1][0].mechanism = how or UNSUPPORTED
        # The media type answers (collector 1.13.0): 0033's lists from the capture's own answers
        # (engines.media_types, recorder_types, media_source_types), judged from the session's capture page
        mixed = cams.value("capabilities", "media_type_answers") if cams else None
        if (mime := media_types_view(mixed)) is not None:
            how = engines.applies("capabilities.media_type_answers", "media_types", mime, features)
            if (gap := engines.media_type_gaps(engines.media_type_answers(mixed), features)) or not how:
                self.row("browser", "capabilities.media_type_answers", mime, mime, "UNSUPPORTED", key="media_types",
                         reason=gap or engines.not_applied("media_types"), alternative=ON_DEVICE)  # fmt: skip
                how = None
            else:
                self.row("browser", "capabilities.media_type_answers", mime, mime, key="media_types",
                         reason=engines.plan_reason("media_types", how, engines.WEBKIT_MEDIA_TYPES_REASON))  # fmt: skip
            self.rows[-1][0].mechanism = how or UNSUPPORTED
        # the device's WebGL beyond env.webgl_caps: WebKit patches 0017-0019, where the library has them
        for adapter, parameter, source, want, key, acc, why in (
            engines.webgl_plan(self.docs) if self.p.enabled_adapters.webgl and "gpu" in self.docs else []
        ):
            if how := engines.applies(parameter, key, want, features):
                self.row(adapter, parameter, source, want, key=key, reason=engines.plan_reason(key, how, why))
                self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = how, acc
            else:
                self.row(adapter, parameter, source, want, "UNSUPPORTED", key=key, reason=engines.not_applied(key),
                         alternative=ON_DEVICE)  # fmt: skip
                self.rows[-1][0].mechanism = UNSUPPORTED
        # engine output an Apple device's WebKit session changes (NaN, Math, the FFT layout)
        system_text = {"text"} if self.env.get("font_render") == "system" else set()  # not 0084's CoreText rules
        patched = engines.engine_output_patches(self.docs, features, self.host_classes | system_text)
        for row, _key in self.rows:
            if row.parameter in patched and row.plan == "INFO" and row.reason == COMPARED_REASON:
                row.mechanism, row.accuracy, row.reason = patched[row.parameter]
        if device:  # an Apple device: its raster and text parameters (0038) and Apple's ICU of the prefix
            self._webkit_engine_rows(features)
        if self.p.enabled_adapters.browser:  # the network stack of the browser the session claims, with its identity
            target = impersonate_for(
                os_family=self.val("platform", "os_family"),
                engine="webkit",
                browser=self.val("browser", "family"),
                version=self.val("browser", "version"),
            )
            routed = self.host.tls and tls_proxy.supports(str(target))
            h3 = tls.H3_PLAN.format(target=target, path="its UDP: direct, SOCKS5 UDP ASSOCIATE or the namespace's")
            if routed:
                order = header_order_for(self.val("platform", "os_family"), self.val("browser", "family"))
                want = {"impersonate": target, **({"header_order": order} if order else {})}
                self.row("browser", tls.PARAMETER, None, want, reason=tls.PLAN_REASON)
                self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = tls.MECHANISM, tls.ACCURACY
                self.row("browser", tls.H3_PARAMETER, None, {"alt_svc": True}, reason=h3)
                self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = tls.MECHANISM, tls.ACCURACY
            else:  # no curl_cffi, or one without the target: tls.open_route opens no route (each request would 502)
                why = f"{self.host.tls_reason or tls.NEEDS}; {tls.HINT}"
                why = tls.NO_TARGET.format(target=target) if self.host.tls else why
                reason = f"{why}. WebKitGTK's GnuTLS fingerprint stays"
                for parameter, requested in (
                    (tls.PARAMETER, {"impersonate": target}),
                    (tls.H3_PARAMETER, {"alt_svc": True}),
                ):
                    self.row("browser", parameter, None, requested, "UNSUPPORTED", reason=reason, alternative=ON_DEVICE)
                    self.rows[-1][0].mechanism = UNSUPPORTED
            if (self.val("capabilities", "apis") or {}).get("webrtc"):  # Safari has WebRTC: on the session's relay
                device = self.val("capabilities", "webrtc_ice")
                want, note = webrtc.plan_shape(device)
                if routed and "webrtc" in features:
                    self.row("browser", webrtc.PARAMETER, device, want, reason=webrtc.PLAN_REASON + note)
                    self.rows[-1][0].mechanism, self.rows[-1][0].accuracy = webrtc.MECHANISM, webrtc.ACCURACY
                elif routed:
                    self.row("browser", webrtc.PARAMETER, device, want, "UNSUPPORTED", reason=engines.NO_WEBRTC,
                             alternative=ON_DEVICE)  # fmt: skip
                    self.rows[-1][0].mechanism = UNSUPPORTED
                else:
                    self.row("browser", webrtc.PARAMETER, device, want, "UNSUPPORTED",
                             reason=webrtc.NO_ROUTE.format(why=reason), alternative=ON_DEVICE)  # fmt: skip
                    self.rows[-1][0].mechanism = UNSUPPORTED


def _json(v: Any) -> JsonValue:
    return sorted(v) if isinstance(v, set) else v


def typed_snapshot(doc: DeviceSnapshotDoc) -> DeviceSnapshotDoc:
    """A value of the wrong JSON type (the snapshot's validation reports it) counts as not captured here; an entry the
    capture has no value for stays, with its status and note (why it is missing: no such API, a permission)."""
    keep = [o for o in doc.observations
            if o.status not in ("available", "user_declared")
            or well_typed(o.category, o.current_name, o.value)]  # fmt: skip
    return doc if len(keep) == len(doc.observations) else doc.model_copy(update={"observations": keep})


def noise_over_class(r: ExpectedRow, readback: bool = False) -> None:
    """A device-class row under the profile's noise: the noise lies over the class's output, so what
    it leaves is compared (render.canvas_cpu's getImageData readback, unless `readback` noises it too;
    audio.offline_render_masked is a row of its own); a row with nothing the noise leaves is not compared."""
    if not readback and r.parameter == "render.canvas_cpu" and isinstance(r.source, dict) and r.source.get("readback"):
        r.requested, r.reason = {"readback": r.source["readback"]}, r.reason + NOISE_OVER_CLASS
    else:
        r.plan, r.reason, r.accuracy = "INFO", PROFILE_NOISE, None  # the exports carry the profile's noise


def resolve(
    profile: LabProfileCreate,
    snapshots_by_id: dict[str, DeviceSnapshotDoc],
    host: HostInfo,
    noised: dict[str, dict[str, str]] | None = None,
) -> Resolved:
    """`noised`: snapshot id -> its browser noise (Registry.browser_noise: with the device's other captures); without
    it, what each snapshot itself shows (lds.devicelab.noise.browser_noise)."""
    issues = Issues()
    snapshots_by_id = {k: typed_snapshot(d) for k, d in snapshots_by_id.items()}
    chosen = {str(k): v for k, v in profile.configuration_settings.sources.items()}
    sources = {c: chosen.get(c, profile.source_snapshot_id) for c in CATEGORIES}
    docs: dict[str, DeviceSnapshotDoc] = {}
    for cat, sid in sources.items():
        if sid in snapshots_by_id:
            docs[cat] = snapshots_by_id[sid]
        else:
            issues.add("error", "logic", "missing_snapshot", f"{cat}: snapshot {sid} does not exist", category=cat)
    composite = len(set(sources.values())) > 1
    own = snapshots_by_id.get(profile.source_snapshot_id)
    platform = os_name(own) if own else None
    host = host.for_platform(platform)  # the font library's files of the profile's OS (and those of none)
    cfg = profile.configuration_settings
    # a profile's values come only from saved devices of its own platform (a 422 at the API)
    for cat, sid in sorted(chosen.items()):
        if sid in snapshots_by_id and (theirs := os_name(snapshots_by_id[sid])) != platform:
            issues.add("error", "logic", "foreign_platform", f"{cat}: snapshot {sid} is a {theirs or 'unknown'} "
                       f"device; a {platform or 'unknown'} profile takes values only from {platform or 'unknown'} "
                       "devices", PLATFORM_HINT, cat, f"configuration_settings.sources.{cat}")  # fmt: skip
    for path, what in host_choices(cfg) if platform != host.host_os else []:  # else another platform's values
        issues.add("error", "logic", "host_platform", f"{what}: this {host.host_os} host's own values in a "
                   f"{platform or 'unknown'} profile; they are offered only on a {platform or 'unknown'} host",
                   HOST_HINT, None, path)  # fmt: skip
    if cfg.cpu.cpu_class in CLASS_ENV and cfg.cpu.cpu_class not in CPU_CLASS_OS.get(platform or "", ()):
        fits = ", ".join(sorted(CPU_CLASS_OS.get(platform or "", ()))) or "none"
        issues.add("error", "logic", "cpu_class_platform", f"CPU class {cfg.cpu.cpu_class} does not fit a "
                   f"{platform or 'unknown'} device (its classes: {fits})", "choose one of its classes, the "
                   "device's or a saved device's", None, "configuration_settings.cpu.cpu_class")  # fmt: skip
    if mismatch := gpu_cpu_mismatch(docs, cfg.cpu.cpu_class, platform):
        issues.add("error", "logic", "gpu_cpu_mismatch", mismatch, "take the GPU and the CPU from devices of one "
                   "architecture (a saved device's or the CPU class that fits)", "gpu",
                   "configuration_settings.cpu.cpu_class")  # fmt: skip
    from lds.services.font_presets import IDENTITY_PRESET

    if cfg.fonts.source == "preset" and platform not in {*IDENTITY_PRESET, "android"}:
        issues.add("error", "logic", "preset_platform", f"no font preset for a {platform or 'unknown'} device",
                   "choose the device's fonts", None, "configuration_settings.fonts.source")  # fmt: skip
    if composite:
        used = {sid: snapshots_by_id[sid] for sid in set(sources.values()) if sid in snapshots_by_id}
        engines = {d.value("browser", "engine") for d in used.values()} - {None}
        if len(engines) > 1:
            issues.add(
                "error",
                "logic",
                "contradictory_composite",
                f"the composed snapshots come from different engines ({', '.join(sorted(map(str, engines)))})",
                "compose categories from one engine",
            )
        else:
            issues.add(
                "warning",
                "logic",
                "composite",
                "composite profile: its categories come from "
                f"{len(used)} snapshots, so it does not describe one physical device",
            )
    # Engine/host compatibility: LDS runs patched Chromium (Blink) on every host. A WebKit (Safari/iOS) session is a
    # verify and an interactive session on WebKitGTK where the host has it, else string level only — a thorough
    # fingerprinter still reads Blink. Apple WebKit is not available here.
    engine = next((docs[c].value("browser", "engine") for c in ("browser", "platform") if c in docs), None)
    webkit_session = engine == "webkit" and host.webkit
    if engine == "gecko":  # capture still classifies it; a session would be a Firefox profile
        issues.add(
            "error",
            "logic",
            "engine_unsupported",
            "Firefox/Gecko is not supported: LDS does not run a session for this device",
            hint="capture a Chromium-based browser or Safari",
        )
    elif webkit_session:
        wk = host.webkit_features
        t = webkit_port_text(host.host_os)
        issues.add(
            "warning",
            "logic",
            "engine_not_reproducible",
            f"this device runs WebKit: a session verifies it on {t['port']}, "
            "then runs as an interactive WebKit session (the live view, an agent's input) until it stops; there is no "
            "Chromium browser profile. The runner applies the UA, timezone, screen, the device's window and viewport, "
            f"integer scales, Safari's generic font families, the font set ({t['fonts']}) and the audio "
            f"output's channel count ({t['audio']}), the preferred languages{t['locale']}, the permission answers "
            "and a granted geolocation request's position (the session's exit); navigator.platform, cores, "
            "standalone, audioSession, GPU identity, profile "
            "noise, the "
            "screen's available area, color gamut, dynamic range, orientation and refresh rate, a phone's viewport "
            "and safe area, Safari's event surface"
            + (", touch, pointer and hover" if "touch" in wk else "")
            + "".join(f", {what} (patch {n})" for f, n, what in OPTIONAL_PATCHES if f in wk)
            + (", WebGPU on Dawn's Vulkan CPU adapter (build feature webgpu, 0067-0069)" if "webgpu" in wk else "")
            + f" as parameters of the {t['library']}, the only library the backend runs on. "
            + (
                "Its requests leave through a per-session LDS TLS proxy with curl_cffi's model of the device's "
                f"Safari TLS/HTTP2 fingerprint ({t['tls']}: see the plan row). "
                if host.tls
                else f"Its TLS/HTTP2 fingerprint stays {t['own']} (needs the 'tls' extra: curl_cffi, h2). "
            )
            + (
                f"CPU throttling is a whole-process OS quota ({t['quota']}), calibrated on the control "
                "set, not "
                "Chromium's main-thread rate. "
                if host.cpu_quota
                else ""
            )
            + "UNSUPPORTED in the plan and the report, so not applied: "
            + ("WebGPU features and limits its software adapter lacks" if "webgpu" in wk else f"WebGPU ({t['webgpu']})")
            + "".join(f", {what} (no WebKit patch {n} here)" for f, n, what in OPTIONAL_PATCHES if f not in wk)
            + (
                ""
                if host.cpu_quota
                else f", CPU throttling ({host.cpu_quota_reason or 'lds.service needs Delegate=yes'})"
            )
            + ("" if "touch" in wk else ", touch (no WebKit patch 0007 here)"),
            hint="run this device's own browser for full fidelity",
        )
    elif isinstance(engine, str) and engine not in HOST_ENGINES.get(host.host_os, {"blink"}):
        issues.add(
            "warning",
            "logic",
            "engine_not_reproducible",
            f"this device runs {engine}; on a {host.host_os} host LDS reproduces it with Chromium (Blink). The UA, "
            "GPU strings and navigator identity are applied, but the JS/DOM engine stays Blink, so a thorough "
            f"fingerprinter (an engine or bot check) detects Chromium. No host here runs a {engine} backend"
            + (f" ({host.webkit_reason})." if engine == "webkit" and host.webkit_reason else "."),
            hint="capture a Chromium-based browser, or run this device's own browser for full fidelity",
        )
    by_id = noised if noised is not None else {k: noise.browser_noise(d) for k, d in snapshots_by_id.items()}
    b = _Builder(profile, docs, host, webkit=webkit_session, noised={c: by_id.get(sources[c], {}) for c in docs})
    b.platform, b.foreign_host = platform, platform != host.host_os
    b.cpu_class()  # before the rows that compare its output
    adapters = profile.enabled_adapters
    for name, cat in ADAPTER_CATEGORY.items():
        if not getattr(adapters, name):
            b.row(name, "*", None, plan="NOT_REQUESTED", reason="adapter disabled in this profile")
        elif cat in docs:
            getattr(b, name)()
    target_id = profile.performance_settings.target_snapshot_id or profile.source_snapshot_id
    target = snapshots_by_id.get(target_id)
    if adapters.performance:
        if target is None and profile.performance_settings.mode == "relative":
            issues.add("error", "logic", "missing_snapshot", f"throttling target snapshot {target_id} does not exist")
        b.performance(target, target_id, calibrated=not webkit_session)
    else:
        b.row("performance", "*", None, plan="NOT_REQUESTED", reason="adapter disabled in this profile")
    b.noise()  # not an adapter: the noise mode applies to every session of the profile
    b.microphone()
    noise_on = [] if b.safari_protection() else noised_surfaces(cfg)  # Safari's own noise instead (0087)
    some = bool(noise_on) and len(noise_on) < len(SURFACES)
    feats_of_engine = host.webkit_features if webkit_session else host.features
    if cfg.noise_realtime and "audio" in noise_on and "noise_audio_realtime" not in feats_of_engine:
        issues.add(
            "error",
            "apply",
            "noise_realtime_unsupported",
            "noise on a realtime AudioContext's inputs needs "
            "an LDS build with feature noise_audio_realtime (Chromium 0086, WebKit 0077); this one would "
            "refuse it",
            "turn off noise on realtime audio",
            None,
            "configuration_settings.noise_realtime",
        )
    if some and "noise_surfaces" not in (host.webkit_features if webkit_session else host.features):
        issues.add("error", "apply", "noise_surfaces_unsupported", f"noise on {', '.join(noise_on)} only needs an LDS "
                   "build with feature noise_surfaces (--lds-noise-surfaces, LDS_NOISE_SURFACES); this one would "
                   "noise every surface or none", "noise every surface, or none", None,
                   "configuration_settings.surfaces")  # fmt: skip
    try:
        env = BrowserEnvironmentConfig.model_validate(b.env)
    except ValidationError as e:  # every value was checked alone; a combination may still be refused
        issues.add("error", "apply", "environment", f"the resolved environment is invalid: {e.errors()[0]['msg']}")
        env = None
    if webkit_session:
        b.webkit()
    else:  # Sessions.create refuses these with 422 (fail closed, as a browser profile): the plan is INVALID for it
        if host.build is None:
            issues.add("error", "apply", "no_browser", NO_BUILD, NO_BUILD_HINT)
        elif unverified := host.build.get("unverified"):
            issues.add("error", "apply", "build_unverified", BUILD_UNVERIFIED.format(unverified), UNVERIFIED_HINT)
        if noise_on and "profile_noise" not in host.features:
            issues.add("error", "apply", "noise_unsupported", NOISE_UNSUPPORTED, NOISE_HINT)
        elif noise_on and cfg.noise_readback and "profile_noise_readback" not in host.features:
            issues.add("error", "apply", "noise_readback_unsupported", READBACK_UNSUPPORTED, READBACK_HINT)
        if b.identity() != "host" and "webgl_identity" not in host.features:  # auto on a GPU too: never its strings
            issues.add("error", "apply", "webgl_identity_unsupported", IDENTITY_UNSUPPORTED, IDENTITY_HINT)
        if env is not None:
            env = b.mechanisms(env)
    rows = [r for r, _ in b.rows]
    # only when applied: mechanisms() drops it on a build without it; a WebKit session passes it to the engine
    if env is not None and env.noise == "profile":
        covered = {p for s in env.noise_surfaces or SURFACES for p in noise.SURFACES.get(s, ())}
        # profile_noise_v4's keyed pairs leave no mask of the render's low bits the class's: not compared either
        keyed = "profile_noise_v4" in (host.webkit_features if b.webkit_session else host.features)
        noised_rows = (*PROFILE_NOISED, *(("audio.offline_render_masked",) if keyed else ()))
        for r in rows:
            if r.parameter not in covered:  # a surface the profile leaves without noise
                continue
            if r.parameter in noised_rows and r.reason in (COMPARED_REASON, GPU_CANVAS_TEXT):
                r.plan, r.reason, r.accuracy = "INFO", PROFILE_NOISE, None
            elif r.parameter in noised_rows and r.plan == "APPLY" and r.reason in APPLIED_REASON.values():
                noise_over_class(r, env.noise_readback)
    from lds.runtime.browser import emulation

    if env is not None and env.tcp_fingerprint == "auto" and (key := emulation.tcp_signature(env)):
        sig = tcpfp.SIGNATURES[key]  # the base profile's network decides whether it applies: INFO, not APPLY
        rows.append(ExpectedRow(adapter="browser", parameter=tcpfp.PARAMETER, plan="INFO", mechanism=tcpfp.MECHANISM,
                                accuracy="class", requested={"os": key, "p0f": sig["p0f"], "ja4t": sig["ja4t"]},
                                reason=tcpfp.PLAN_REASON.format(label=sig["label"])))  # fmt: skip
    if env is not None and (text := emulation.font_platform(env)) in ("mac", "win"):
        drawn = pingfang_drawn(env.fonts, host.features)
        why = font_plausible(text, host.features, drawn) if env.font_render != "system" else ""  # system: the host's
        for r, key in b.rows:  # their text parameters and rules, not CoreText's or DirectWrite's rasteriser
            if key == "font_platform" and r.accuracy:
                r.accuracy = "plausible"
                r.reason += f"; {why}" if why and r.reason == APPLIED_REASON["font_platform"] else ""
    if env is not None and not audio_class(env, host.features):
        why = audio_plausible(env, host.features)
        for r, key in b.rows:  # vDSP's sums and Apple's, Microsoft's libm are not reproduced (consistency.audio_class)
            if key == "audio_arch" and r.accuracy:
                r.accuracy = "plausible"
                r.reason += f"; {why}" if why and r.reason == APPLIED_REASON["audio_arch"] else ""
    if "barcode_decoder" not in host.features:
        for r, key in b.rows:  # getSupportedFormats() only: detect() finds no barcode without patch 0061
            if key in ("barcode_formats", "barcode_formats_class") and r.accuracy:
                r.accuracy = "plausible"
    fonts_method = docs["fonts"].value("fonts", "method") if "fonts" in docs else None
    return Resolved(
        env=env,
        rows=rows,
        issues=[*issues, *b.issues],
        composite=composite,
        sources=sources,
        fonts_method=fonts_method if isinstance(fonts_method, str) else None,
        platform=platform,
        host_choices=platform == host.host_os,
        recommendations=recommendations(platform, doc_arch(own) if own else None, host),
    )
