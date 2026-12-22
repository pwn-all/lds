"""WebKit runtime backend: runs Safari/iOS (WebKit-engine) profiles on a real WebKit engine instead of Chromium.

LDS picks the engine from the snapshot's browser.engine: "blink" -> the Chromium backend (lds.runtime.browser), "webkit"
-> this one. WebKit natively reproduces the Safari engine surface Blink cannot (no navigator.userAgentData /
deviceMemory / Battery / NetworkInformation, webkit-3d, Apple WebGL strings), so the backend applies only part of the
device's identity on top: user_agent (WebKitSettings), timezone and locale (process environment), screen and device
scale factor (the virtual display), Safari's generic font families and sizes (WebKitSettings), the font set (a closed
fontconfig of the session), the audio output (a PulseAudio server of the session and the stock
WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS), and through parameters of the patched WebKitGTK (native/webkit,
`engine_env`): navigator.platform, hardwareConcurrency, the Apple-only navigator.standalone / navigator.audioSession,
the WebGL GPU identity, profile noise v2 and, with the optional patches 0007, 0033-0039, 0041 and 0042
(FEATURE_MARKERS), touch, pointer and hover, the device's media types and FairPlay key system, its storage quota and
Accept-Language, Safari's CSS, system colors, system fonts and form controls, a raster without this host's traits, its
cameras and microphone, its speech voices and Safari's WebAuthn answers; Safari's ApplePaySession and the standard
Picture-in-Picture API, answer-only (0043, 0044). The runner also answers stock WebKitGTK APIs
for the session: the preferred languages, the profile's permission states and a granted geolocation request's position
(the session's exit). No script is injected into pages. CPU throttling is an OS mechanism instead: a cgroup v2 cpu.max
quota on the runner's process tree where systemd delegates a cgroup to LDS (lds.platform.linux.cgroup), on Windows a
duty cycle of its job object's processes (lds.platform.cpu_quota). WebGL
restrictions and the audio sample rate are not applied without their optional patches (0018; 0025, which PATCH_FEATURES
finds with 0026-0031 in the manifest); Device Lab reports them UNSUPPORTED (lds.devicelab.engines).
The engine runs in a system-python subprocess (runner.py, needs PyGObject +
WebKitGTK) under a virtual display, because the LDS venv carries no GI bindings. Every run has its own HOME and XDG
directories: no fontconfig, WebKit website data or audio server of the service user reaches it.
With patches 0017-0019 WebGL is the device's: an OffscreenCanvas has WebGL in workers, as in Safari
(the AllowWebGLInWorkers switch); extensions, WebGL 2, limits and shader precision are lowered to the device's; and
WEBGL_debug_shaders gives the Metal source Safari's ANGLE backend translates to.

Stock WebKitGTK is not supported: the backend runs only on the LDS WebKitGTK, built into its own prefix
(/opt/lds-webkitgtk-<version>, native/webkit/build.sh) with a manifest (lds-webkit.json) whose SHA-256 of the library
must match, and loaded by the runner through LD_LIBRARY_PATH and GI_TYPELIB_PATH (`status`, and every runner checks the
library it loaded), so a value LDS sets is never silently left to the stock engine. The prefix compiles in features the
Ubuntu package leaves out (WebRTC, Gamepad, speech synthesis, EME, device orientation, orientation events, iOS CSS,
WebGPU on Dawn's Vulkan CPU adapter); each sits behind a WebKit feature switch the runner sets for every session
(BUILD_SWITCHES: off unless asked), so a session that asks for none has the stock package's surface.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ctypes
import ctypes.util
import functools
import hashlib
import hmac
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Collection, Iterator
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from lds.core.errors import LdsError
from lds.platform import fontconfig, vulkan
from lds.platform.desktop import Desktop, open_pipes
from lds.runtime.browser.discovery import binary_sha256
from lds.runtime.browser.emulation import (
    coretext_localized_rules,
    face_files,
    fontconfig_conf,
    fontconfig_hidden,
    fontconfig_scan,
    fontconfig_select,
    hidden_targets,
    reject_files,
)
from lds.schemas.environment import EXT_PARAM_LIMITS, FontFace
from lds.services import apple_names

RUNNER = Path(__file__).with_name("runner.py")
SYS_PY = "/usr/bin/python3"  # the system python carries the WebKitGTK GI bindings; the LDS venv does not
# Windows: the LDS WebKit for Windows (native/webkit/win), driven by runner_win.py through WebKit's WebDriver and
# MiniBrowser under LDS's own Python; no virtual display, fontconfig or audio server
WINDOWS = sys.platform == "win32"
RUNNER_WIN = Path(__file__).with_name("runner_win.py")
# macOS: the LDS WebKit for macOS (native/webkit/mac, the Cocoa port), driven by runner_mac.py on a WKWebView of the
# prefix's frameworks (PyObjC) under LDS's own Python; no virtual display, fontconfig or audio server
MAC = sys.platform == "darwin"
RUNNER_MAC = Path(__file__).with_name("runner_mac.py")
WEBKIT_ENGINES = frozenset({"webkit"})


def wants_webkit(engine: str | None) -> bool:
    """A device whose browser engine is WebKit should run on the WebKit backend, not Chromium."""
    return engine in WEBKIT_ENGINES


# WebKit's own UNMASKED_VENDOR/RENDERER_WEBGL (WebGLRenderingContextBase.cpp, every port): Safari's generalised GPU
# identity on every Apple device, with WEBGL_debug_renderer_info offered. GPU identity masked is these.
SAFARI_GPU = {"unmasked_vendor": "Apple Inc.", "unmasked_renderer": "Apple GPU"}
# WebKit's own GPUAdapterInfo (each field the adapter name's first word: "Apple GPU" without LDS_WEBGPU_ADAPTER) and
# isFallbackAdapter (never: Safari's Metal adapter is none), as Safari reports them on every Apple device
SAFARI_WEBGPU = {**dict.fromkeys(("vendor", "architecture", "device", "description"), "apple"), "is_fallback": False}
# One string each LDS patch compiles into libwebkit2gtk (native/webkit/patches 0001-0006, 0008-0016): the parameters
# it reads, and the preference key of a feature switch 0008 adds.
PATCH_MARKERS = ("LDS_NAVIGATOR_PLATFORM", "LDS_HARDWARE_CONCURRENCY", "LDS_NAVIGATOR_STANDALONE",
                 "LDS_NAVIGATOR_AUDIO_SESSION", "LDS_WEBGL_MASKED", "LDS_NOISE_KEY",
                 "LdsOrientationEventsEnabled", "LDS_WEBRTC_UDP_RELAY", "LDS_NEXT_HOP_HEADER", "LDS_TOUCH_EVENTS",
                 "LDS_SCREEN_AVAIL", "LDS_GESTURE_EVENTS", "LDS_DEVICE_ORIENTATION", "LDS_MOBILE_VIEWPORT",
                 "LDS_DISPLAY_REFRESH_HZ")  # fmt: skip
# Markers the Windows port's library does not carry (their code is GStreamer's, or the port never runs
# it): not required of it, and the features they mark stand without them
WINDOWS_ABSENT = {"LDS_SKIA_PORTABLE": "0038: the port never calls SkGraphics::Init, so Skia never leaves the code "
                                       "paths it was compiled for (the linker drops the switch)"}  # fmt: skip
# ... and those the Cocoa port's frameworks do not carry: their files are GTK's, GLib's or GStreamer's, or the Cocoa
# build compiles them out (native/webkit/README.md, macOS)
MAC_ABSENT = {
    "LDS_AUDIO_DSP": "0026 is GStreamer's FFT: the Cocoa port's is vDSP itself, Safari's layout (audio_dsp_apple)",
    # 0035: the quota is the network process's (NetworkStorageManager, in WebKit.framework), its Accept-Language
    # libsoup's: Cocoa's comes from the override languages (engines: the engine's own)
    "LDS_STORAGE_QUOTA_BYTES": "0035's quota is read by the network process (WebKit.framework), not WebCore",
    # mac 0013 reads it in WebKit.framework's UI process (its display link timer), not in the WebCore checked here
    "LDS_DISPLAY_REFRESH_HZ": "0016 is GLib's vblank timer; Cocoa's counterpart (mac 0013) is in WebKit.framework",
    "LDS_MEDIA_RECORDER": "0061 is GStreamer's: the Cocoa port's MediaRecorder is Safari's own (safari_recorder)",
    # 0063: its null sink is GStreamer's (Cocoa plays to CoreAudio at mac 0014's rate); its live microphone is mac 0035
    "LDS_AUDIO_SINK": "0063's null sink is GStreamer's: the Cocoa port's live microphone is mac 0035's (audio_live)",
    "LDS_CORETEXT": "0084 is the Skia port's text: the Cocoa port's text is CoreText itself (Safari's)",
    "LDS_PATH_COVERAGE": "0086 is the Skia port's raster: the Cocoa port's canvas is CoreGraphics itself (Safari's)",
}
# ... and the mac layer's own parameters (native/webkit/mac/patches 0011, 0012), required of the Cocoa port
MAC_MARKERS = ("LDS_SCREEN_SIZE", "LDS_FONT_FAMILIES")
ABSENT = WINDOWS_ABSENT if WINDOWS else MAC_ABSENT if MAC else {}


def required_markers() -> tuple[str, ...]:
    """The LDS patches' markers a library must have on this platform (PATCH_MARKERS less this port's ABSENT, and the
    mac layer's own on macOS)."""
    return tuple(m for m in PATCH_MARKERS if m not in ABSENT) + (MAC_MARKERS if MAC else ())


# The LDS WebKitGTK prefix: LDS_WEBKIT_PREFIX, else the newest /opt/lds-webkitgtk-* with a manifest.
PREFIX_ENV = "LDS_WEBKIT_PREFIX"
OPT = Path("/opt")
WIN_OPT = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "LDS"  # lds-webkit-<version> prefixes there
MAC_OPT = Path.home() / "Library" / "Application Support" / "LDS"  # lds-webkit-<version> prefixes there (macOS)
MANIFEST = "lds-webkit.json"
BUILD = ("native/webkit/win/build.cmd" if WINDOWS else "native/webkit/mac/manifest.py (after the Mac build)" if MAC
         else "native/webkit/build.sh")  # fmt: skip
# The build features of the prefix (lds-webkit.json "features") -> the WebKit feature switches (WebKitSettings) that
# show each to pages. The runner sets every one for each session, off unless asked (run(build_features=...)): a
# session that asks for none has the stock Ubuntu package's surface, the one the library is compared with.
BUILD_SWITCHES = {
    "webrtc": ("PeerConnection", "WebRTCEncodedTransform"),  # the latter: RTCRtpScriptTransform, RTCEncoded*Frame
    "gamepad": ("Gamepads",),
    "speech_synthesis": ("SpeechSynthesisAPI",),
    "encrypted_media": ("EncryptedMediaAPI",),
    "legacy_encrypted_media": ("LegacyEncryptedMediaAPI",),
    "media_source_workers": ("MediaSourceInWorker",),
    "device_orientation": ("DeviceOrientationEvent",),  # 0008: also DeviceMotionEvent and the window handlers
    "orientation_events": ("LdsOrientationEvents",),  # 0008: window.orientation, onorientationchange
    "text_autosizing": ("TextAutosizing",),  # -webkit-text-size-adjust
    "overflow_scrolling_css": ("LegacyOverflowScrollingTouch",),  # -webkit-overflow-scrolling
    "touch_callout_css": ("LdsWebkitTouchCallout",),  # 0008: -webkit-touch-callout
    "webgpu": ("WebGPU",),  # navigator.gpu on Dawn's Vulkan CPU adapter (0067-0069), never a GPU of this host
}
# Stock WebKit preferences a device's surface needs (feature switches, off on GTK): set only for such a device.
SCREEN_ORIENTATION = "ScreenOrientationAPI"  # screen.orientation (Safari on iOS and macOS)
ORIENTATION_PERMISSION = "DeviceOrientationPermissionAPI"  # DeviceOrientationEvent/DeviceMotionEvent.requestPermission
PUSH = "PushAPI"  # PushManager (Safari on macOS; iOS only in a home-screen web app)
NOTIFICATIONS = "Notifications"  # window.Notification (Safari on macOS; iOS only in a home-screen web app)
SPEECH_RECOGNITION = "SpeechRecognition"  # webkitSpeechRecognition (Safari on iOS and macOS)
MANAGED_MEDIA_SOURCE = "ManagedMediaSource"  # ManagedMediaSource (Safari 17.1+ on iOS and macOS)
WEBTRANSPORT = "WebTransport"  # window.WebTransport: the Cocoa port's session, on Linux LDS's own (device_switches)
IOS_CSS = ("text_autosizing", "overflow_scrolling_css", "touch_callout_css")  # Safari on iOS's own CSS properties
STORAGE_API = ("StorageAPI", "StorageAPIEstimate")  # navigator.storage and estimate(): on in Safari, off on GTK
AUDIO_GESTURE = "RequiresUserGestureForAudioPlayback"  # an AudioContext starts suspended until a tap or click: iOS's
# default, macOS Safari's autoplay policy (sites may not play sound); off on GTK, where it ran at once
# Map captured keys to WebKit preferences, native switches and existing environment settings.
# Keep direct lists ahead of interface fallbacks when both measure the same feature.
STOCK_KEY_FEATURES = (
    ("window", "CloseWatcher", "CloseWatcher"),
    ("window", "Temporal", "Temporal"),
    ("window", "CSSFunctionRule", "CSSFunctionAtRule"),
    ("window", "CSSFunctionDeclarations", "CSSFunctionAtRule"),
    ("window", "CSSFunctionDescriptors", "CSSFunctionAtRule"),
    ("window", "GamepadHapticActuator", "GamepadVibrationActuator"),
    ("window", "IDBRecord", "IndexedDBGetAllRecordsAndGetAllOptions"),
    ("window", "originAgentCluster", "OriginAgentCluster"),
    ("window", "FileSystemHandle", "FileSystem"),
    ("window", "FileSystemHandle", "AccessHandle"),  # createWritable needs it too; sync handles in workers
    ("window", "FileSystemWritableFileStream", "FileSystemWritableStream"),
    ("window", "ImageCapture", "ImageCapture"),
    ("window", "WebTransport", "WebTransport"),
    ("navigator", "share", "WebShare"),
    ("navigator", "canShare", "WebShareFileAPI"),
    ("document", "fullscreenEnabled", "FullScreen"),
    ("document", "exitPointerLock", "PointerLock"),
    ("document", "ariaNotify", "IsARIANotify"),
    ("document", "customElementRegistry", "ScopedCustomElementRegistry"),
)
KEY_FEATURES = (
    *STOCK_KEY_FEATURES,
    ("window", "DisposableStack", "ExplicitResourceManagement"),
    ("window", "AsyncDisposableStack", "ExplicitResourceManagement"),
    ("window", "SuppressedError", "ExplicitResourceManagement"),
    ("window", "SVGPathSeg", "NativeSVG"),
    ("window", "QuotaExceededError", "NativeQuota"),
    ("window", "RemotePlayback", "RemotePlayback"),
    ("window", "MediaSessionCoordinator", "MediaSessionCoordinator"),
    ("window", "ApplePayError", "NativePayError"),
    ("window", "ApplePaySetup", "NativePaySetup"),
    ("window", "DigitalCredential", "NativeDigital"),
    ("window", "AuthenticatorResponse", "NativeAuth"),
    ("window", "AuthenticatorAssertionResponse", "NativeAssertion"),
    ("window", "AuthenticatorAttestationResponse", "NativeAttestation"),
    ("window", "HTMLModelElement", "ModelElement"),
    ("window", "ImageDecoder", "NativeImageDecoder"),
    ("window", "WebTransportWriter", "NativeTransportWriter"),
    ("WebTransport", "exportKeyingMaterial", "NativeTransportExport"),
    ("WebTransport", "responseHeaders", "NativeResponseHeaders"),
    ("WebTransportSendStream", "getWriter", "NativeTransportOverride"),
    ("WebTransportDatagramDuplexStream", "incomingMaxBufferedDatagrams", "NativeBufferedDatagrams"),
    ("window", "browser", "EnvironmentNamespace"),
    ("window.readonly", "browser", "NativeBrowserReadonly"),
    ("window.getters", "browser", "NativeBrowserGetter"),
    ("window", "ApplePaySession", "EnvironmentApplePay"),
    ("window", "TouchEvent", "EnvironmentTouch"),
    ("Touch", "radiusX", "NativeTouchGeometry"),
    ("TouchEvent", "initTouchEvent", "NativeTouchGesture"),
    ("window", "ongesturestart", "EnvironmentGestureHandlers"),
    ("window", "Notification", "Notifications"),
    ("window", "PushManager", "PushAPI"),
    ("window", "MediaSourceHandle", "EnvironmentMediaWorker"),
    ("MediaSource.static", "canConstructInDedicatedWorker", "EnvironmentMediaWorker"),
    ("window", "WebKitMediaKeys", "EnvironmentLegacyKeys"),
    ("HTMLMediaElement", "webkitKeys", "EnvironmentLegacyKeys"),
    ("window", "ManagedMediaSource", "ManagedMediaSource"),
    ("window", "webkitSpeechRecognition", "SpeechRecognition"),
    ("window", "MediaSource", "MediaSource"),
    ("window", "SourceBuffer", "MediaSource"),
    ("window", "orientation", "LdsOrientationEvents"),
    ("navigator", "globalPrivacyControl", "LdsGPC"),
    ("html_element", "headingOffset", "HeadingOffset"),
    ("html_element", "headingReset", "HeadingOffset"),
    ("html_element", "autocorrect", "NativeAutocorrect"),
    ("html_element", "writingSuggestions", "NativeWriting"),
    ("html_element", "autocapitalize", "NativeCapitalize"),
    ("html_element", "enterKeyHint", "EnterKeyHint"),
    *(
        ("computed_style", f"corner-{corner}-shape", "CSSCornerShape")
        for corner in (
            "top-left",
            "top-right",
            "bottom-left",
            "bottom-right",
            "start-start",
            "start-end",
            "end-start",
            "end-end",
        )
    ),
    ("computed_style", "object-view-box", "CSSObjectViewBox"),
    ("computed_style", "user-select", "NativeUserSelect"),
    ("computed_style", "hyphenate-limit-lines", "NativeLines"),
    ("computed_style", "-webkit-tap-highlight-color", "LdsTapHighlight"),
    ("computed_style", "-webkit-overflow-scrolling", "LegacyOverflowScrollingTouch"),
    ("computed_style", "-webkit-touch-callout", "LdsWebkitTouchCallout"),
    ("computed_style", "-webkit-text-size-adjust", "TextAutosizing"),
    ("computed_style", "text-decoration-inset", "CSSTextDecorationInset"),
    ("computed_style", "white-space-trim", "CSSWhiteSpaceTrim"),
    ("computed_style", "wrap-inside", "CSSWrapInside"),
    ("computed_style", "dynamic-range-limit", "SupportHDRDisplay"),
    ("computed_style", "font-variant-emoji", "CSSFontVariantEmoji"),
    ("computed_style", "-apple-pay-button-style", "LdsPayStyle"),
    ("CSSStyleProperties", "-webkit-tap-highlight-color", "LdsTapHighlight"),
    ("CSSStyleProperties", "-webkit-overflow-scrolling", "LegacyOverflowScrollingTouch"),
    ("CSSStyleProperties", "-webkit-touch-callout", "LdsWebkitTouchCallout"),
    ("CSSStyleProperties", "-webkit-text-size-adjust", "TextAutosizing"),
    ("CSSStyleProperties", "text-decoration-inset", "CSSTextDecorationInset"),
    ("CSSStyleProperties", "white-space-trim", "CSSWhiteSpaceTrim"),
    ("CSSStyleProperties", "wrap-inside", "CSSWrapInside"),
    ("CSSStyleProperties", "corner-top-left-shape", "CSSCornerShape"),
    ("CSSStyleProperties", "corner-shape", "CSSCornerShape"),
    ("CSSStyleProperties", "object-view-box", "CSSObjectViewBox"),
    ("CSSStyleProperties", "user-select", "NativeUserSelect"),
    ("CSSStyleProperties", "hyphenate-limit-lines", "NativeLines"),
    ("CSSStyleProperties", "fit-tolerance", "NativeFitTolerance"),
    ("CSSContainerRule", "conditions", "NativeConditions"),
    ("HighlightRegistry", "highlightsFromPoint", "NativeHighlights"),
    ("CSSStyleProperties", "hyphenate-limit-chars", "LdsHyphenateChars"),
    ("CSSStyleProperties", "dynamic-range-limit", "SupportHDRDisplay"),
    ("CSSStyleProperties", "-apple-pay-button-style", "LdsPayStyle"),
    ("CSSStyleProperties", "font-variant-emoji", "CSSFontVariantEmoji"),
    ("HTMLInputElement", "alpha", "InputTypeColorEnhancements"),
    ("HTMLInputElement", "colorSpace", "InputTypeColorEnhancements"),
    ("HTMLInputElement", "switch", "SwitchControl"),
    ("HTMLAnchorElement", "attributionSourceId", "PrivateClickMeasurement"),
    ("HTMLAnchorElement", "attributionSourceNonce", "PrivateClickMeasurementFraudPrevention"),
    ("PointerEvent", "altitudeAngle", "AltitudeAngle"),
    ("PointerEvent", "azimuthAngle", "AzimuthAngle"),
    ("window", "GPUError", "NativeGPUError"),
    ("window", "NavigationPrecommitController", "NativePrecommit"),
    ("NavigationTransition", "committed", "NativeTransition"),
    ("GPUAdapterInfo", "subgroupMinSize", "NativeSubgroups"),
    ("GPUAdapterInfo", "subgroupMaxSize", "NativeSubgroups"),
    ("GPUTexture", "textureBindingViewDimension", "NativeGPUView"),
    ("ServiceWorkerRegistration", "getNotifications", "NotificationEvent"),
    ("ServiceWorkerRegistration", "showNotification", "NotificationEvent"),
    ("Element", "currentCSSZoom", "EnableElementCurrentCSSZoom"),
    ("FontFace", "ascentOverride", "CSSFontFaceMetricOverrideDescriptors"),
    ("CSSFontFaceDescriptors", "ascentOverride", "CSSFontFaceMetricOverrideDescriptors"),
    ("ImageData", "colorSpace", "CanvasColorSpace"),
    ("WebGLRenderingContext", "drawingBufferColorSpace", "CanvasColorSpace"),
    ("WebGL2RenderingContext", "drawingBufferColorSpace", "CanvasColorSpace"),
    ("AudioTrack", "configuration", "TrackConfiguration"),
    ("VideoTrack", "configuration", "TrackConfiguration"),
    ("HTMLVideoElement", "showCaptionDisplaySettings", "CaptionDisplaySettings"),
    ("MediaSession", "setCameraActive", "MediaSessionCaptureToggleAPI"),
    ("MediaSession", "setMicrophoneActive", "MediaSessionCaptureToggleAPI"),
    ("MediaSession", "setScreenshareActive", "MediaSessionCaptureToggleAPI"),
    ("MediaSession", "coordinator", "MediaSessionCoordinator"),
    ("MediaSession", "playlist", "MediaSessionPlaylist"),
    ("MediaMetadata", "trackIdentifier", "MediaSessionPlaylist"),
    ("HTMLMediaElement", "remote", "RemotePlayback"),
    ("SourceBuffer", "changeType", "SourceBufferChangeType"),
    ("Symbol", "dispose", "ExplicitResourceManagement"),
    ("Symbol", "asyncDispose", "ExplicitResourceManagement"),
    ("Iterator.prototype", "@@dispose", "ExplicitResourceManagement"),
    ("Iterator", "zip", "NativeZip"),
    ("Iterator", "zipKeyed", "NativeZip"),
    ("Iterator.prototype", "chunks", "IteratorChunking"),
    ("Iterator.prototype", "windows", "IteratorChunking"),
    ("Iterator.prototype", "includes", "IteratorIncludes"),
    ("Iterator.prototype", "join", "IteratorJoin"),
    ("ApplePaySession", "applePayCapabilities", "NativePayCapabilities"),
    ("DataTransferItemList", "item", "NativeItem"),
    ("CSSSupportsRule", "matches", "NativeSupports"),
    ("CSSMediaRule", "matches", "NativeMedia"),
    ("GestureEvent", "clientX", "NativeGesture"),
    ("SVGPathElement", "animatedPathSegList", "NativeSVG"),
    ("Request", "duplex", "LdsDuplex"),
    ("HTMLMediaElement", "removeTextTrack", "LdsRemoveTrack"),
)
# Optional patches, by feature: a library without them still runs the backend, and their rows stay UNSUPPORTED. Each
# marker is a parameter the patch reads; a run passes a feature's parameters only to a library that has it.
FEATURE_MARKERS = {
    "touch": ("LDS_MAX_TOUCH_POINTS", "LDS_POINTER", "LDS_HOVER"),  # 0007: touch, pointer, hover
    "webgl_workers": ("LDS_WEBGL_IN_WORKERS",),  # 0017: WebGL for an OffscreenCanvas in workers
    # 0018: the device's extensions, WebGL 2, limits (ANGLE's caps) and shader precision
    "webgl_caps": (
        "LDS_WEBGL_EXTENSIONS",
        "LDS_WEBGL2_EXTENSIONS",
        "LDS_WEBGL2_DISABLED",
        "LDS_WEBGL_LIMITS",
        "LDS_WEBGL_PRECISION",
    ),
    "webgl_msl": ("LDS_WEBGL_TRANSLATED_SOURCE",),  # 0019: WEBGL_debug_shaders' source in Metal (ANGLE's MSL)
    "media_types": ("LDS_MEDIA_TYPES", "LDS_MEDIA_ENCODE_TYPES"),  # 0033: the device's media types
    "media_source_types": ("LDS_MEDIA_SOURCE_TYPES",),  # 0104: MediaSource's own list; audio/aacp, video/mp2t named
    "eme_fairplay": ("LDS_EME",),  # 0034: Safari's FairPlay Streaming key system (com.apple.fps)
    "storage_languages": ("LDS_STORAGE_QUOTA_BYTES", "LDS_ACCEPT_LANGUAGE"),  # 0035: quota, Accept-Language
    "safari_pointer": ("LDS_TOUCH_RADIUS", "LDS_TOUCH_FORCE", "LDS_NATURAL_SCROLL"),  # 0141
    "focus_colors": ("LDS_FOCUS_LIGHT", "LDS_FOCUS_DARK"),  # 0135
    "apple_css": ("LDS_APPLE_CSS",),  # 0036: -apple-* keywords, system colors, system font sizes
    "render_theme": ("LDS_RENDER_THEME",),  # 0037: Safari's form control style sheet; 0045: its metrics
    "portable_raster": ("LDS_SKIA_PORTABLE", "LDS_TEXT_RENDERING"),  # 0038: Skia without the host ISA, Apple text
    "capture_devices": ("LDS_CAPTURE_DEVICES",),  # 0039: the device's cameras and microphones (mock sources)
    "capture_files": ("LDS_CAPTURE_LIST",),  # 0056: the same with any label, a camera playing a photo or video file
    "default_speaker_label": ("LDS_DEFAULT_SPEAKER_LABEL",),  # 0060: "Default - <speaker>" in the device's language
    "safari_recorder": ("LDS_MEDIA_RECORDER",),  # 0061: MediaRecorder's MP4 names and bit rates as Safari's
    # 0062: LDS_CAPTURE_LIST's camera modes, white balance, torch, mounting (found by its key, it has no parameter)
    "camera_modes": ("white_balance",),
    "speech_voices": ("LDS_SPEECH_VOICES",),  # 0041: speechSynthesis.getVoices() of the device, spoken silently
    "webauthn": ("LDS_WEBAUTHN",),  # 0042: PublicKeyCredential and its answers without a person
    "noise_readback": ("LDS_NOISE_READBACK",),  # 0048: getImageData gets the profile noise too (opt-in)
    # 0063: silent audio outputs (no audio server) and a live microphone playing LDS's ring file (LDS_CAPTURE_LIST)
    "audio_live": ("LDS_AUDIO_SINK",),
    "camera_live": ("LDS: camera ring is not ready",),  # 0064: a camera file ending in .ring is a live ring
}
WEBGL_IN_WORKERS = "AllowWebGLInWorkers"  # the stock preference 0017 needs (off on GTK)
WEBGL_GPU_PROCESS = "UseGPUProcessForWebGL"  # the stock preference 0072 needs (off on GTK): WebGL in the GPU process
# the stock preference (on in WebKitGTK): a 2D canvas drawn by Skia on this host's GL. Off with 0038's portable raster,
# whose host-independent canvas is Skia's CPU raster: on the host's GL the pixels are its driver's, and without a GPU
# that is Mesa's llvmpipe, which compiles each new shader on the page's thread (a page's first canvas: 2.6 s, not 0.1 s)
CANVAS_GPU = "CanvasUsesAcceleratedDrawing"
# getShaderPrecisionFormat's keys (the capture page's webgl.precision): LDS_WEBGL_PRECISION's entries, in this order
PRECISIONS = tuple(
    f"{s}.{p}"
    for s in ("VERTEX_SHADER", "FRAGMENT_SHADER")
    for p in ("LOW_FLOAT", "MEDIUM_FLOAT", "HIGH_FLOAT", "LOW_INT", "MEDIUM_INT", "HIGH_INT")
)
# Optional patches 0025-0031, 0043 and 0044, by the feature name each declares (its LDS-Features
# line), which build.sh records in lds-webkit.json "features": the parameter the engine reads. JSC options (JSC_*) are
# read by libjavascriptcoregtk; the others' names are compiled into libwebkit2gtk, where every runner looks for those
# it sets.
PATCH_FEATURES = {
    "large_viewport": "LDS_LARGE_VIEWPORT",  # 0242: lvh with a phone browser's bars shown
    "safari_platform": "LDS_SAFARI_PLATFORM",  # 0131: Mac, iPhone or iPad page defaults
    "partitioned_cookies": "LDS_PARTITIONED_COOKIES",  # 0230: Soup CHIPS
    "external_texture": "LDS_EXTERNAL_TEXTURE",  # 0231: Dawn video planes
    "safari27": "LDS_SAFARI_KEYS",  # 0109: Safari 27 WebKit and JavaScriptCore surface
    "safari272": "JSC_ldsSafari",  # 0181: the runtime rules of every Safari 27 release, and 27.2's own answers
    "audio_sample_rate": "LDS_AUDIO_SAMPLE_RATE",  # 0025: AudioContext.sampleRate and baseLatency
    "audio_dsp_apple": "LDS_AUDIO_DSP",  # 0026: vDSP's packed FFT layout (=apple)
    "nan_canonical": "JSC_ldsCanonicalNaNStores",  # 0027: ARM's default NaN in float stores
    "math_library": "JSC_ldsMathLibrary",  # 0028: Math from lds-math/lib<name>.so (cr: CORE-MATH; apple: 0180)
    "media_source_managed": "LDS_MEDIA_SOURCE",  # 0029: an iPhone's ManagedMediaSource without MediaSource (=managed)
    "web_page_namespace": "LDS_WEB_PAGE_NAMESPACE",  # 0030: window.browser
    "airplay": "LDS_AIRPLAY",  # 0031: AirPlay's media element surface, no receiver
    "video_presentation_mode": "LDS_VIDEO_PRESENTATION_MODE",  # 0031: webkitSetPresentationMode and the rest
    "apple_pay": "LDS_APPLE_PAY",  # 0043: ApplePaySession and PaymentRequest's Apple Pay method (can-pay, cannot-pay)
    "picture_in_picture": "LDS_PICTURE_IN_PICTURE",  # 0044: the standard Picture-in-Picture API, no window
    "crios_globals": "LDS_CRIOS_SCRIPTS",  # 0051: Chrome for iOS's page-world scripts (__gCrWeb, _injected_<id>)
    # 0068: the device's WebGPU features (an allow-list); with it LDS_WEBGPU_LIMITS and LDS_WEBGPU_ADAPTER (webgpu_env)
    "swiftshader_buffers": "LDS_SWIFTSHADER_BUFFERS",  # 0210 and Dawn 0183
    "safari_gpu": "LDS_SAFARI_GPU",  # 0190: SwiftShader and Dawn on Safari 27.2+
    "webgpu_caps": "LDS_WEBGPU_FEATURES",
    "webgl_swiftshader": "LDS_WEBGL_SWIFTSHADER",  # 0071: WebGL on ANGLE's Vulkan and the prefix's SwiftShader
    "noise_surfaces": "LDS_NOISE_SURFACES",  # 0074: 0006's noise on the listed surfaces only (canvas, webgl, audio)
    "audio_output_latency": "LDS_AUDIO_OUTPUT_LATENCY",  # 0076: AudioContext.outputLatency, the device's (GTK, Windows)
    "coretext_text": "LDS_CORETEXT",  # 0084: CoreText's advances, emoji, metrics, boxes and cascade (=mac)
    "path_coverage_apple": "LDS_PATH_COVERAGE",  # 0086: a path's anti-aliasing as CoreGraphics' (=apple)
    "ice_ports": "LDS_ICE_PORTS",  # 0125: Apple devices use the high UDP port range
    "safari_rtc": "LDS_SAFARI_RTC",  # 0126: the Safari RTP profile on every Apple device
    "safari_lan_candidates": "LDS_RTC_LAN_ADDRESS",  # 0237: a host candidate's address after capture permission
    "safari_rtc_codecs": "LDS_WEBRTC_CODECS",  # 0130: captured audio/video codecs and extensions by direction
    "fingerprinting_protections": "LDS_FINGERPRINTING_PROTECTIONS",  # 0087: Safari's own fingerprinting protection
    "fingerprinting_protections_ios": "LDS_FINGERPRINTING_PROTECTIONS",  # 0103: an iPhone's (=ios, iOS's screen rule)
    "safari_image_encoder": "LDS_IMAGE_ENCODER",  # 0117: Safari PNG/JPEG container encoding
    "extra_image_decoders": "LDS_IMAGE_DECODERS",  # 0119: runtime-loaded HEIF/HEIC and TIFF decoders + Accept
    "safari_media_requests": "LDS_MEDIA_REQUESTS",  # 0120: Safari media HTTP requests (identity, 0-1 probe, session id)
    "safari_ui_strings": "LDS_UI_LOCALE",  # 0121: localized form validation and control strings
    "safari_hyphenation": "LDS_HYPHENATION_DIR",  # 0122: sandbox hyphenation dictionary path and locale filter
    "safari_media_capabilities": "LDS_MEDIA_CAPABILITIES",  # 0123: Safari MediaCapabilities and WebCodecs answers
}
# The script message handlers Chrome for iOS's page-world scripts post to (gcrweb's registerFrame, error reporting):
# registered with the stock API, they make window.webkit.messageHandlers, as a WKWebView app's (runner.py).
CRIOS_HANDLERS = ("FrameBecameAvailable", "WindowErrorResultHandler")
APPLE_PAY = ("can-pay", "cannot-pay")  # LDS_APPLE_PAY's values: the device's ApplePaySession.canMakePayments()
MATH_LIBRARY = "cr"  # lds-math/libcr.so in the prefix: CORE-MATH's correctly rounded functions (build.sh)
APPLE_MATH = "apple"  # lds-math/libapple.so: Apple silicon's tan, acos, atan, acosh, asinh, atanh; 0180 adds its hypot
# Features of the manifest that are neither WebKit feature switches nor a parameter of their own: Apple's ICU in the
# prefix (build.sh) and 0045's Safari control metrics, which 0037's LDS_RENDER_THEME switches on (its LDS-Features).
# 0059's speakers in LDS_CAPTURE_LIST (0056's parameter), which also needs WebKit's speaker preferences (SPEAKERS).
# 0075's groupId classes in LDS_CAPTURE_LIST ("group") and 0077's audio_realtime in LDS_NOISE_SURFACES (0074's).
# 0074's profile_noise_v3: the translucent rule with 0006's LDS_NOISE_KEY, and noise_webgl_export: a
# WebGL canvas's export from the pixels the device's export encodes. 0069's webgpu_external_video: a video's frame and
# a WebCodecs VideoFrame as copyExternalImageToTexture sources on Dawn (webgpu-4). 0078's profile_noise_v4: Chromium
# 0095's keyed pairs with the same LDS_NOISE_KEY (no mask of low bits gives the class's values back). 0079's
# camera_controls: LDS_CAPTURE_LIST's per-camera "controls" (0056's parameter). 0080's noise_readback_webgl: with 0048's
# LDS_NOISE_READBACK a WebGL canvas's reads take the 2D rule (Chromium 0101). 0081's noise_parallel_rows: the pixel
# rule of a large rect in chunks of rows on free helper threads (LDS_NOISE_KEY's, the same bytes). 0082's (mac 0037's)
# webrtc_tcp_relay: WebRTC's TCP (TURN over TCP and TLS) through LDS_WEBRTC_UDP_RELAY's TCP request.
# 0083's webrtc_turn_tls: TURN's TLS is the relay's (the session's Safari ClientHello), the agent speaks plain TURN.
# 0088's coretext_webkit_cascade: 0084's LDS_CORETEXT=mac draws text after system-ui as Safari's WebKit walks it.
# 0089's coretext_shared_faces: one font run per hidden face (Arabic after system-ui joined), .SF Arabic's line gap 0.
# 0090's audio_arith_apple: 0026's LDS_AUDIO_DSP=apple also runs Apple's float libm and fused multiply-adds in WebAudio.
# 0108's audio_vdsp_apple: 0026's LDS_AUDIO_DSP=apple also runs Accelerate's FFT where it is modelled, macOS's cos
# in the analyser's window, its hypot and vDSP_vdbcon's form.
# 0091's coretext_text_order: 0084's LDS_CORETEXT=mac sums simple text in the text's order, as Safari's WidthIterator.
# 0092's coretext_precision: 0084's LDS_CORETEXT=mac kerns, advances gvar faces and boxes glyphs as CoreText computes.
# 0093's coretext_metrics: 0084's LDS_CORETEXT=mac takes CoreText's line metrics and WidthIterator's boxes and sums.
# 0094's coretext_gx_arithmetic: 0084's LDS_CORETEXT=mac takes CoreText's GX instances, kern variations, cross-stream
# boxes, right-to-left kerning and run order, and a composite cascade entry's hidden face at its named instance.
# 0095's coretext_run_advances: 0084's LDS_CORETEXT=mac gives complex text a variable face's CTRun advances (float).
# 0096's hvgl_outlines: with LDS_CORETEXT=mac an hvgl face's outlines (PingFang off a Mac) from native/hvgl.
# 0099's coretext_system_font_family: with LDS_CORETEXT=mac "System Font" by name is an ordinary family (Helvetica's
# fallback, not system-ui's cascade), so a Mac Safari identity's set shows it (resolver), as Safari 27.2 finds it.
# 0101's coretext_fallback_variations, coretext_pingfang_ui, coretext_weight_fallback: with LDS_CORETEXT=mac a PingFang
# fallback face at the text's weight and CoreText's trak rule for the copy, .PingFang UI SC's Text face for Han after
# system-ui, the system font's fallback at the text's weight (macOS 27.2's walks per weight).
# 0105's coretext_cjk_language: with LDS_CORETEXT=mac a hidden CJK face after the system font in Safari's own weight
# steps, a content language's CJK faces as Safari 27.2 draws them (ja without .Hiragino Sans GB Interface, zh-Hant's
# .PingFang UI TC).
# 0107's coretext_system_wght: with LDS_CORETEXT=mac the system font's instance at the CSS weight's wght, as
# Safari realizes it (Ultralight's 'Ab' at 100 was 0.06 px narrower at 10 px).
# 0106's media_source_containers: with 0104's LDS_MEDIA_SOURCE_TYPES MediaSource answers and demuxes a Mac's Safari's
# QuickTime, 3GPP, MPEG-TS, Ogg and AAC+ (AppendPipeline: qtdemux, tsdemux, oggdemux, ADTS as audio/mpeg).
# coretext_marks: the prefix's HarfBuzz (native/webkit/harfbuzz, build.sh; win/ports/harfbuzz) shapes Arabic marks as
# CoreText with LDS_CORETEXT=mac (UAX #53 under morx, no optional ligature through a reordered cluster, morx machines
# that skip deleted glyphs, an Arabic morx font's own mark advances, no AAT pair kerning across a mark).
# 0183's coretext_ios: 0084's LDS_CORETEXT=ios is an iPhone's or iPad's CoreText (whole-pixel line metrics, its emoji
# boxes and families); with LDS_APPLE_CSS the system font keywords have the sizes and weights Safari 27 computes.
# 0182's safari_paths: with LDS_SAFARI_PLATFORM an ellipse is CoreGraphics' four cubics and a stroke hit test is exact.
# 0180's math_library_apple: 0028's ldsMathLibrary=apple, Math.hypot and CSS hypot() as Apple silicon computes them.
MANIFEST_FEATURES = frozenset({"apple_icu", "math_library_apple", "form_control_metrics", "capture_speakers",
                               "webgpu_swiftshader", "swiftshader_subgroups", "shader_arithmetic",
                               "safari_push", "safari_transport", "safari_image_decoder",
                               "webgpu_gpu_process", "webgl_gpu_process", "capture_groups",
                               "safari_webcodecs", "safari_messages",
                               "noise_audio_realtime", "profile_noise_v3", "profile_noise_v4", "noise_webgl_export",
                               "webgpu_external_video", "camera_controls", "noise_readback_webgl",
                               "noise_parallel_rows", "webrtc_tcp_relay", "webrtc_turn_tls",
                               "coretext_hidden", "coretext_webkit_cascade", "coretext_shared_faces",
                               "audio_arith_apple", "coretext_text_order", "coretext_precision",
                               "coretext_metrics", "coretext_gx_arithmetic", "coretext_run_advances",
                               "hvgl_outlines", "coretext_marks", "coretext_system_font_family",
                               "coretext_fallback_variations", "coretext_pingfang_ui",
                               "coretext_weight_fallback", "coretext_cjk_language",
                               "media_source_containers", "coretext_system_wght", "audio_vdsp_apple",
                               "canvas_color_space", "safari_paths", "coretext_ios"})  # fmt: skip
SAFARI_HYPHENATION_LOCALES = "en,en-gb,de,fr,es,it,pt,nl,sv,nb,da,fi,pl,cs,hu,ru,uk,el,hr,sk,ca"
SPEAKERS = ("ExposeSpeakers", "ExposeSpeakersWithoutMicrophone")  # Safari's (Cocoa's) default: on
# The family names Safari's system fonts have on the page (patch 0036: system-ui, the font shorthands' families);
# with LDS_APPLE_CSS the session's fontconfig aliases them to the device's system font.
APPLE_SYSTEM_FAMILIES = (
    "system-ui", "-apple-system", "-apple-menu", "-apple-status-bar",
    *(f"UICTFontTextStyle{s}" for s in ("Headline", "Body", "Subhead", "Footnote", "Caption1", "Caption2",
                                        "ShortHeadline", "ShortBody", "ShortSubhead", "ShortFootnote",
                                        "ShortCaption1", "TallBody", "Title0", "Title1", "Title2", "Title3", "Title4")),
)  # fmt: skip
# Safari's design generics (WebKit's createSystemDesignFont on Cocoa; WebKitGTK takes them as family names): the Mac's
# New York, SF Rounded and SF Mono, aliased where the session's set has the family (without them
# the default font draws every ui-serif, ui-rounded and ui-monospace string wider or narrower than Safari 27.2)
APPLE_DESIGN_FAMILIES = {"ui-serif": ".New York", "ui-rounded": ".SF NS Rounded", "ui-monospace": ".SF NS Mono"}
NO_TOUCH = (
    "touch points, pointer and hover need LDS WebKit patch 0007 (LDS_MAX_TOUCH_POINTS, LDS_POINTER, LDS_HOVER), which "
    "the WebKitGTK this host loads lacks"
)


def status() -> tuple[str, str]:
    """("ok", library path) when this host runs the WebKit backend on the LDS WebKitGTK prefix; else ("stock", why)
    when there is none, or the library the runner loads from it lacks the LDS patches, ("unverified", why) when the
    prefix's lds-webkit.json does not match its library, or ("missing", why) without WebKitGTK, its GI bindings, a
    virtual display, pulseaudio or fontconfig's fc-match. Probed once per prefix, and again when the probed library
    file is replaced; run() also checks the library each runner loads."""
    return _current()[:2]


def features() -> frozenset[str]:
    """What the prefix the runner loads has: its build features (lds-webkit.json, keys of BUILD_SWITCHES), its
    optional patches (FEATURE_MARKERS), e.g. {"touch"} for 0007, and those its manifest lists (PATCH_FEATURES)."""
    state, _why, _lib, found = _current()
    return found if state == "ok" else frozenset()


def build_info() -> dict[str, Any] | None:
    """The verified manifest of the prefix sessions run on (lds-webkit.json, without its build flags), None when the
    backend is not available."""
    where = prefix()
    data = manifest(where)[0] if where and status()[0] == "ok" else None
    if data is None or where is None:
        return None
    keep = ("webkit_version", "source", "built_at", "lib", "lib_sha256", "features", "not_built")
    return {"prefix": str(where), **{k: data[k] for k in keep if k in data},
            "patches": [p.get("name") for p in data.get("patches") or [] if isinstance(p, dict)]}  # fmt: skip


def prefix() -> Path | None:
    """The configured LDS WebKitGTK prefix or the newest installed release."""
    if env := os.environ.get(PREFIX_ENV):
        return Path(env)
    found = []
    where = WIN_OPT if WINDOWS else MAC_OPT if MAC else None
    for meta in where.glob(f"lds-webkit-*/{MANIFEST}") if where else OPT.glob(f"lds-webkitgtk-*/{MANIFEST}"):
        if meta.parent.name.endswith("-candidate"):
            continue
        try:
            found.append((str(json.loads(meta.read_text(encoding="utf-8")).get("built_at", "")), meta.parent))
        except (OSError, ValueError, AttributeError):
            continue
    return max(found)[1] if found else None


# The prefix's own ICU (build.sh's Apple ICU, its time zone data the build's): its i18n library and the suffix of its
# symbols. The Cocoa port uses macOS's libicucore, whose zones are the OS's.
ICU_I18N = None if MAC else ("bin/icuin78.dll", "_78") if WINDOWS else ("lib/libicui18napple.so.78", "_78_apple")


@functools.cache  # shortcut: a prefix replaced in place is seen after LDS restarts (dlopen keeps the old library)
def _icu(where: Path | None) -> tuple[Any, Any] | None:
    """ucal_getTZDataVersion and ucal_getCanonicalTimeZoneID of the prefix's ICU; None without them."""
    import ctypes

    if where is None or ICU_I18N is None or not (where / ICU_I18N[0]).is_file():
        return None
    try:
        lib = ctypes.CDLL(str(where / ICU_I18N[0]))
        names = ("getTZDataVersion", "getCanonicalTimeZoneID")
        version, canonical = (getattr(lib, f"ucal_{n}{ICU_I18N[1]}") for n in names)
    except (OSError, AttributeError):
        return None
    version.restype, version.argtypes = ctypes.c_char_p, [ctypes.POINTER(ctypes.c_int)]
    return version, canonical


def icu_tz_version(where: Path | None) -> str | None:
    """ucal_getTZDataVersion of the prefix's ICU ("2026e"); None without one of its own (the Cocoa port)."""
    import ctypes

    if (got := _icu(where)) is None:
        return None
    status = ctypes.c_int(0)
    version = got[0](ctypes.byref(status))
    return version.decode() if status.value <= 0 and version else None


def icu_knows_zone(where: Path | None, zone: str) -> bool | None:
    """Whether the prefix's ICU has the IANA zone `zone` (ucal_getCanonicalTimeZoneID: a system zone); None without an
    ICU of its own. A zone it lacks would give the page UTC, as ICU's Etc/Unknown."""
    import ctypes

    if (got := _icu(where)) is None:
        return None
    fn = got[1]
    units = zone.encode("utf-16-le")
    src = (ctypes.c_uint16 * (len(units) // 2)).from_buffer_copy(units)
    out, system, status = (ctypes.c_uint16 * 128)(), ctypes.c_int8(0), ctypes.c_int(0)
    fn(src, len(src), out, len(out), ctypes.byref(system), ctypes.byref(status))
    return status.value <= 0 and bool(system.value)


def check_zone(where: Path | None, zone: str | None) -> None:
    """a WebKit session does not start with a zone its prefix's ICU lacks (a page would get UTC), as an
    unknown --lds-timezone stops LDS Chromium (exit 64)."""
    if zone and icu_knows_zone(where, zone) is False:
        raise LdsError(
            "timezone_unknown",
            f"the LDS WebKit prefix's ICU (tz {icu_tz_version(where) or 'unknown'}) has no time zone {zone}: pages "
            "would get UTC",
            status=422,
            hint="rebuild the WebKit prefix (native/webkit/build.sh takes ICU's current zone data), or set a zone it "
            "has",
        )


@functools.cache
def plays_usac() -> bool:
    """Whether this host's FFmpeg, WebKitGTK's AAC decoder (gst-libav), decodes xHE-AAC: libavcodec 61.19 (7.1) on."""
    if WINDOWS or MAC or not (name := ctypes.util.find_library("avcodec")):
        return False
    try:
        return ctypes.CDLL(name).avcodec_version() >= 61 << 16 | 19 << 8
    except (OSError, AttributeError):
        return False


def runner_env(where: Path) -> dict[str, str]:
    """The runner's LD_LIBRARY_PATH, GI_TYPELIB_PATH and GST_PLUGIN_PATH: the prefix's WebKitGTK, JavaScriptCore,
    typelibs and GStreamer WebRTC elements ahead of the host's. Its web, network and GPU processes inherit them."""

    def first(var: str, path: Path) -> str:
        return f"{path}{os.pathsep}{os.environ[var]}" if os.environ.get(var) else str(path)

    if WINDOWS:  # the build's bin directory: WebDriver.exe, MiniBrowser.exe and the DLLs they load
        env = {"PATH": first("PATH", where / "bin"), "LDS_WEBKIT_BIN": str(where / "bin")}
        gst = where / "gstreamer"  # win/0015's media: the GStreamer runtime bundled in the prefix, its plugins only
        if (gst / "bin").is_dir():
            env["PATH"] = f"{where / 'bin'}{os.pathsep}{gst / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"
            env["GST_PLUGIN_SYSTEM_PATH_1_0"] = str(gst / "lib" / "gstreamer-1.0")
            env["GST_PLUGIN_SCANNER_1_0"] = str(gst / "libexec" / "gstreamer-1.0" / "gst-plugin-scanner.exe")
        if (where / "cacert.pem").is_file():  # win/0018: the prefix's roots beside the lazily filled Windows store
            env["LDS_CA_BUNDLE"] = str(where / "cacert.pem")
            # the ICE agent's OpenSSL (TURN over TLS, 0082) has no roots of its own on Windows: OPENSSLDIR is the
            # GStreamer SDK's build path; the same bundle, unless this host names one
            if not os.environ.get("SSL_CERT_FILE"):
                env["SSL_CERT_FILE"] = str(where / "cacert.pem")
        return env
    if MAC:  # this process and WebKit's XPC services load the prefix's frameworks (dyld; libxpc gives __XPC_ ones on)
        frameworks = str(where / "Frameworks")
        return {"DYLD_FRAMEWORK_PATH": frameworks, "__XPC_DYLD_FRAMEWORK_PATH": frameworks,
                "LDS_WEBKIT_FRAMEWORKS": frameworks}  # fmt: skip
    out = {"LD_LIBRARY_PATH": first("LD_LIBRARY_PATH", where / "lib"),
           "GI_TYPELIB_PATH": first("GI_TYPELIB_PATH", where / "lib" / "girepository-1.0"),
           "GST_PLUGIN_PATH": first("GST_PLUGIN_PATH", where / "lib" / "gstreamer-1.0")}  # fmt: skip
    if (heif_plugins := where / "lib" / "libheif" / "plugins").is_dir():
        out["LIBHEIF_PLUGIN_PATH"] = first("LIBHEIF_PLUGIN_PATH", heif_plugins)
    return out


def manifest(where: Path) -> tuple[dict[str, Any] | None, str]:
    """(lds-webkit.json, "") when the prefix's manifest names its library and that file has the SHA-256 it records;
    else (None, why)."""
    meta = where / MANIFEST
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, f"no readable {meta}: {where} is not an LDS WebKitGTK prefix (build it with {BUILD})"
    lib, want = (data.get("lib"), data.get("lib_sha256")) if isinstance(data, dict) else (None, None)
    if not isinstance(lib, str) or not isinstance(want, str) or not want:
        return None, f"{meta} names no library and SHA-256 (build the prefix with {BUILD})"
    if not (where / lib).resolve().is_relative_to(where.resolve()):
        return None, f"{meta} names a library outside the prefix: {lib}"
    got = binary_sha256(where / lib)
    if got is None:
        return None, f"{where / lib} cannot be read to check its SHA-256"
    if got != want.lower():
        return None, f"{where / lib} has SHA-256 {got}, its {meta} says {want}: the library was replaced"
    if WINDOWS:  # the DLLs beside the library are not hashed: only this user and administrators may change them
        from lds.platform import windows

        for d in (where, where / "bin"):
            if writer := windows.others_may_write(str(d)):
                return None, f"{d}: {writer} (another user could plant a DLL: native/webkit/win/manifest.py)"
    return data, ""


def _current() -> tuple[str, str, tuple[str, int, int, int] | None, frozenset[str]]:
    where = prefix()
    key = (str(where or ""), os.environ.get("LD_LIBRARY_PATH", ""), os.environ.get("GI_TYPELIB_PATH", ""),
           required_markers())  # fmt: skip
    probed = _probe(*key)
    lib = probed[2]
    if lib and lib != _file_id(lib[0]):
        _probe.cache_clear()
        probed = _probe(*key)
    return probed


def _file_id(path: str) -> tuple[str, int, int, int] | None:
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return path, st.st_ino, st.st_mtime_ns, st.st_size


def _stock(lib: str, missing: list[str]) -> str:
    return (
        f"the WebKitGTK this host loads ({lib}) is not the LDS-patched library (no {', '.join(missing)}): stock "
        f"WebKitGTK is not supported; build the LDS WebKitGTK prefix with {BUILD}"
    )


def _no_prefix() -> str:
    if WINDOWS or MAC:
        where = (WIN_OPT if WINDOWS else MAC_OPT) / "lds-webkit-<version>" / MANIFEST
        return f"no LDS WebKit prefix ({where}, or {PREFIX_ENV}): build it with {BUILD}"
    return (
        f"no LDS WebKitGTK prefix (/opt/lds-webkitgtk-<version>/{MANIFEST}, or {PREFIX_ENV}): the system WebKitGTK is "
        f"stock and not supported; build the prefix with {BUILD} (native/webkit/README.md)"
    )


@functools.cache
def _probe(
    where: str, _ld_library_path: str, _gi_typelib_path: str, markers: tuple[str, ...]
) -> tuple[str, str, tuple[str, int, int, int] | None, frozenset[str]]:
    """Loads the WebKitGTK the runner would load from the prefix `where` and looks for the markers in that file
    (without a prefix: the host's own, to tell a stock WebKitGTK from none)."""
    if WINDOWS or MAC:  # runner_win.py and runner_mac.py run under this Python, without a display server or fontconfig
        if not where:  # the system's WebKit (macOS's) is not LDS's, and Windows has none: no prefix, no backend
            return "missing", _no_prefix(), None, frozenset()
    elif not (shutil.which("xvfb-run") and Path(SYS_PY).exists()):
        return "missing", "no virtual display (xvfb-run) or system python3 for the WebKitGTK runner", None, frozenset()
    elif not shutil.which("fc-match"):  # without it a run fails
        return "missing", "no fontconfig's fc-match (the session's closed font set) here", None, frozenset()
    data: dict[str, Any] | None = None
    if where:
        data, why = manifest(Path(where))
        if data is None:
            return "unverified", why, _file_id(str(Path(where) / MANIFEST)), frozenset()
    optional = [m for ms in FEATURE_MARKERS.values() for m in ms]
    try:
        cmd = [sys.executable, str(RUNNER_WIN if WINDOWS else RUNNER_MAC)] if WINDOWS or MAC else [SYS_PY, str(RUNNER)]
        cmd += ["--probe", *markers, *optional]
        env = {**os.environ, **runner_env(Path(where))} if where else None
        proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30, env=env)
        found = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        found = None
    if found is None:
        why = ("no PyObjC WebKit bindings for LDS's Python (pip install pyobjc-framework-WebKit)" if MAC else
               "no WebKitGTK 4.1 with its GI bindings (gir1.2-webkit2-4.1, python3-gi) on this host")  # fmt: skip
        return ("stock" if where else "missing"), (f"{where}: {why}" if where else why), None, frozenset()
    lib, missing = str(found["lib"]), set(found["missing"]) - ABSENT.keys()
    if data is None:  # the host's WebKitGTK, without a prefix
        return "stock", _no_prefix(), _file_id(lib), frozenset()
    own = Path(where) / str(data["lib"])
    if Path(lib).resolve() != own.resolve():
        why = f"the runner loaded {lib}, not the prefix's {own} (LD_LIBRARY_PATH or GI_TYPELIB_PATH of this process)"
        return "stock", why, _file_id(lib), frozenset()
    if missing & set(markers):
        return "stock", _stock(lib, [m for m in markers if m in missing]), _file_id(lib), frozenset()
    have = {f for f, ms in FEATURE_MARKERS.items() if not missing & set(ms)}
    listed = BUILD_SWITCHES.keys() | PATCH_FEATURES.keys() | MANIFEST_FEATURES  # what the manifest may name
    have |= {f for f in data.get("features") or [] if f in listed}
    have -= set(data.get("not_built") or {})  # compiled in, without what it needs in this build (the Windows port's)
    # without 0063 a run crashes without a server
    if not (WINDOWS or MAC) and "audio_live" not in have and not shutil.which("pulseaudio"):
        return "missing", "no pulseaudio (the session's own audio server; 0063 needs none) here", None, frozenset()
    return "ok", lib, _file_id(lib), frozenset(have)


def available() -> bool:
    """True when this host can run the WebKit backend: a virtual display and the LDS-patched WebKitGTK."""
    return status()[0] == "ok"


def lan_address(env: dict[str, Any]) -> str:
    """LDS_RTC_LAN_ADDRESS: the profile's own address on a home network, the same in every session."""
    own = env.get("noise_seed") or json.dumps(env, sort_keys=True, default=str)
    net, host = hashlib.sha256(f"lds-lan/{own}".encode()).digest()[:2]
    return f"192.168.{net}.{2 + host % 252}"


def noise_key(seed: str) -> str:
    """LDS_NOISE_KEY for a profile noise seed: K = U64LE(HMAC-SHA256(seed, "lds-noise/profile/v1")[0:8]), the key
    LDS Chromium patch 0007 derives from --lds-farbling-seed, as 16 lowercase hex digits."""
    mac = hmac.new(bytes.fromhex(seed), b"lds-noise/profile/v1", hashlib.sha256).digest()
    return f"{int.from_bytes(mac[:8], 'little'):016x}"


def webgl_software(env: dict[str, Any], features: Collection[str]) -> bool:
    """0071: WebGL on ANGLE's Vulkan and the prefix's SwiftShader (LDS_WEBGL_SWIFTSHADER), never the host's, unless the
    resolver chose this host's GPU (two modes: Device Lab's WebGL auto on a GPU of the profile's own
    OS); then the port's stock backend: Metal on Cocoa, Direct3D 11 in the Windows GPU process (win/0023)."""
    return "webgl_swiftshader" in features and env.get("webgl") != "gpu"


def webgl_rendering(env: dict[str, Any], features: Collection[str]) -> str:
    """What draws a session's WebGL (gpu.rendering's labels), as engine_env chooses it."""
    if env.get("webgl") == "disabled":
        return "WebGL off"
    if webgl_software(env, features):
        return "SwiftShader (software)"
    return "this host's GPU (" + ("Metal" if MAC else "Direct3D 11" if WINDOWS else "ANGLE on its GL") + ")"


def engine_env(
    env: dict[str, Any],
    *,
    standalone: bool | None = None,
    audio_session: bool = False,
    pointer: str | None = None,
    hover: bool | None = None,
    touch: bool = False,
    device: dict[str, Any] | None = None,
    webgl: dict[str, Any] | None = None,
    webgl_caps: bool = False,
    features: Collection[str] = (),
) -> dict[str, str]:
    """Parameters of the LDS-patched WebKitGTK (native/webkit/patches) for a profile environment; the web process
    inherits them from the runner and applies them in the engine, workers included. Absent = stock WebKitGTK.
    `standalone` / `audio_session`: the Apple-only navigator surface the device had (None / False: absent);
    `pointer` ("coarse"/"fine") / `hover`: the device's primary pointer and hover media values; `touch`: the library
    has patch 0007 (features()), which these and the touch points need; `device`: its screen, viewport and Safari
    event surface (lds.devicelab.engines.webkit_device: patches 0011-0015, 0026-0031); `webgl`: the device's WebGL
    surface (lds.devicelab.engines.webkit_surface: "workers", "precision", "translated_source"; patches 0017-0019,
    given only where the library has them); `webgl_caps`: the library has patch 0018, which env.webgl_caps (the
    resolver's allow-lists, WebGL 2 and limits) needs; `features`: the prefix's (features()), which the optional
    patches' parameters need, 0068's WebGPU ones (webgpu_env) too. Also the stock WebKitGTK parameter for the audio
    output's channel count and, with 0025, its rate (env.audio_output)."""
    out: dict[str, str] = {**device_env(in_language(device or {}, env), features), **webgl_env(webgl or {})}
    if "safari_pointer" in features:
        if out.get("LDS_SAFARI_PLATFORM") in ("iphone", "ipad"):
            contact = env.get("touch_input") or {}
            for name, limit in (("radius", 100), ("force", 1)):
                value = contact.get(name)
                if isinstance(value, int | float) and 0 < value <= limit:
                    out[f"LDS_TOUCH_{name.upper()}"] = str(float(value))
        elif out.get("LDS_SAFARI_PLATFORM") == "mac" and (device or {}).get("natural_scroll", True):
            out["LDS_NATURAL_SCROLL"] = "1"
    if webgl_caps:
        out.update(caps_env(env.get("webgl_caps") or {}))
    webgpu = {"webgpu", "webgpu_caps"} <= set(features) and env.get("webgpu") != "disabled"
    if webgpu:
        out.update(webgpu_env(env.get("webgpu_caps") or {}, env.get("webgl_identity") or {}))
    software = webgl_software(env, features)
    if software:
        out["LDS_WEBGL_SWIFTSHADER"] = "1"
    if "webgpu_swiftshader" in features and (webgpu or software):  # its one SwiftShader's
        out.update(swiftshader_env(env))
        if webgpu and "swiftshader_subgroups" in features:
            sizes = (env.get("webgpu_caps") or {}).get("subgroup_sizes")
            if sizes:
                out["LDS_SWIFTSHADER_SUBGROUPS"] = f"{sizes[0]}-{sizes[1]}"
            elif device and device.get("safari272"):
                out["LDS_SWIFTSHADER_SUBGROUPS"] = "32-32"
        if "shader_arithmetic" in features and "webgl" not in (env.get("host_classes") or ()):
            from lds.runtime.browser.gpu import shader_arithmetic

            identity = env.get("webgl_identity") or (device or {}).get("gpu_identity") or {}
            if arithmetic := shader_arithmetic(identity):
                out["LDS_GPU_ARITHMETIC"] = arithmetic
                if arithmetic == "mali" and env.get("shader_precision") != "highp":
                    out["LDS_SWIFTSHADER_FP16"] = "1"
        if "safari_gpu" in features and device and device.get("safari272") in ("mac", "ios"):
            out["LDS_SAFARI_GPU"] = device["safari272"]
            if webgpu and "swiftshader_buffers" in features and device["safari272"] == "mac":
                out["LDS_SWIFTSHADER_BUFFERS"] = "mac"
            out["LDS_SWIFTSHADER_UBO"] = str(device.get("gpu_uniform_alignment", 16))
            for key in ("point_size", "lod_bias"):
                if value := device.get(f"gpu_{key}"):
                    out[f"LDS_SAFARI_{key.upper()}"] = str(value)
            if device.get("wgsl_subgroups", bool(device.get("safari27"))):
                out["LDS_SAFARI_WGSL_SUBGROUPS"] = "1"
            if webgpu:
                limits = {
                    "maxBindGroups": 11,
                    "maxDynamicUniformBuffersPerPipelineLayout": 44 if device["safari272"] == "mac" else 65535,
                    "minUniformBufferOffsetAlignment": 32,
                    **((env.get("webgpu_caps") or {}).get("limits") or {}),
                }
                out.update(webgpu_env({"limits": limits}, {}))
    rate = (env.get("audio_output") or {}).get("sample_rate")
    if "audio_sample_rate" in features and isinstance(rate, int) and 3000 <= rate <= 384000:  # 0025
        out["LDS_AUDIO_SAMPLE_RATE"] = str(rate)
    latency = (env.get("audio_output") or {}).get("output_latency")
    if "audio_output_latency" in features and isinstance(latency, int | float) and 0 < latency <= 1:  # 0076
        out["LDS_AUDIO_OUTPUT_LATENCY"] = repr(float(latency))
    fps = env.get("max_fps")
    if isinstance(fps, int) and 1 <= fps <= 240:  # 0016: the display timer at the device's rate (requestAnimationFrame)
        out["LDS_DISPLAY_REFRESH_HZ"] = str(fps)
        out["WEBKIT_FORCE_VBLANK_TIMER"] = "1"  # stock: never a DRM monitor of this host's own display
    channels = (env.get("audio_output") or {}).get("channels")
    if channels:  # AudioDestination::maxChannelCount() reads it instead of enumerating the audio devices
        out["WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS"] = str(int(channels))
        out["LDS_AUDIO_CHANNELS"] = str(int(channels))  # the Cocoa port's (mac 0014), not this Mac's output
    # 0007; a device without touch gets 0, never the host's own touch screen (Windows hosts report theirs)
    points = env.get("max_touch_points") if env.get("touch") else 0 if env.get("touch") is False else None
    if touch and isinstance(points, int) and 0 <= points <= 10:
        out["LDS_MAX_TOUCH_POINTS"] = str(points)
    if touch and pointer in ("coarse", "fine"):
        out["LDS_POINTER"] = pointer
    if touch and hover is not None:
        out["LDS_HOVER"] = "hover" if hover else "none"
    ua = env.get("user_agent") or ""
    if env.get("platform") in ("MacIntel", "iPhone", "iPod", "iPad") or any(
        token in ua for token in ("Macintosh", "iPhone", "iPod", "iPad")
    ):
        if "ice_ports" in features:
            out["LDS_ICE_PORTS"] = "high"
        if "safari_rtc" in features:
            out.setdefault("LDS_SAFARI_RTC", "27")  # RTP profile version (device_env has the device's: 27.2)
    if env.get("platform"):
        out["LDS_NAVIGATOR_PLATFORM"] = str(env["platform"])  # 0001
    if env.get("hardware_concurrency"):
        out["LDS_HARDWARE_CONCURRENCY"] = str(int(env["hardware_concurrency"]))  # 0002
    if standalone is not None:
        out["LDS_NAVIGATOR_STANDALONE"] = "true" if standalone else "false"  # 0003
    if audio_session:
        out["LDS_NAVIGATOR_AUDIO_SESSION"] = "1"  # 0004
    ident = env.get("webgl_identity") or {}  # 0005, as Chromium patch 0006
    if ident.get("mode") == "device":  # masked: WebKit's own strings are Safari's generalised ones (SAFARI_GPU)
        for key in ("vendor", "renderer", "unmasked_vendor", "unmasked_renderer"):
            # a value equal to WebKit's own is not passed: the patch would also drop WEBGL_debug_shaders
            if ident.get(key) and ident[key] != SAFARI_GPU.get(key):
                out[f"LDS_WEBGL_{key.upper()}"] = str(ident[key])
    if env.get("noise") == "profile" and env.get("noise_seed"):  # 0006, as Chromium patch 0007
        out["LDS_NOISE_KEY"] = noise_key(str(env["noise_seed"]))
        if env.get("noise_readback"):  # 0048, as Chromium patch 0059; run() drops it for a library without 0048
            out["LDS_NOISE_READBACK"] = "1"
        surfaces = env.get("noise_surfaces")  # Device Lab: some surfaces only (the resolver fails closed without it)
        if isinstance(surfaces, list) and "noise_surfaces" in features:
            out["LDS_NOISE_SURFACES"] = ",".join(surfaces) or "none"
    if env.get("font_render") == "system":  # Device Lab: this host's native text stack, not 0038's Apple parameters
        out.pop("LDS_TEXT_RENDERING", None)
        if "font_render_system" in features:  # CoreText, DirectWrite (Linux: WebKitGTK's own fontconfig, no switch)
            out["LDS_FONT_RENDER"] = "system"
    if "safari_ui_strings" in features and (ui_loc := env.get("locale") or (env.get("languages") or [None])[0]):
        out["LDS_UI_LOCALE"] = str(ui_loc)  # 0121: localized validation and form control strings
    if "LDS_SAFARI_RTC" in out and "safari_lan_candidates" in features:
        out["LDS_RTC_LAN_ADDRESS"] = lan_address(env)  # 0237
    return out


# device (lds.devicelab.engines.webkit_device) key -> (its value that switches the patch on, the feature, the
# parameter's value): Safari's engine output and API set, patches 0026-0031 and 0044
DEVICE_PATCHES = {
    "audio_dsp": ("apple", "audio_dsp_apple", "apple"),
    "nan": ("arm", "nan_canonical", "1"),
    "media_source": ("managed", "media_source_managed", "managed"),
    "web_page_namespace": (True, "web_page_namespace", "1"),
    "airplay": (True, "airplay", "1"),
    "video_presentation_mode": (True, "video_presentation_mode", "1"),
    "picture_in_picture": (True, "picture_in_picture", "1"),
    "coretext": ("mac", "coretext_text", "mac"),
    "path_coverage": ("apple", "path_coverage_apple", "apple"),
    "apple_ice": (True, "ice_ports", "high"),
    "safari_rtc": (True, "safari_rtc", "27"),
    "fingerprinting_protections": (True, "fingerprinting_protections", "1"),
    "image_encoder": ("safari", "safari_image_encoder", "safari"),
    "media_requests": ("safari", "safari_media_requests", "safari"),
    "media_capabilities": ("safari", "safari_media_capabilities", "safari"),
}


CAMERA_MODE_KEYS = ("zoom", "white_balance", "torch", "rotated")  # 0062, beside a camera's "formats"


def in_language(device: dict[str, Any], env: dict[str, Any]) -> dict[str, Any]:
    """The device's capture devices named as its system names them in the profile's language (an iPhone captured in
    Czech, "Přední fotoaparát", runs a French exit as "Caméra avant"; lds.services.apple_names), and WebKit's
    "Default" word in it (0060); a device of no Apple system keeps the captured names."""
    system = {"ios": "ios", "mac": "macos"}.get(str(device.get("apple_css")))
    language = env.get("locale") or (env.get("languages") or [None])[0]
    if system is None or not language or not device.get("capture_devices"):
        return device
    devices = [(d[0], apple_names.device_name(d[1], language, system), *d[2:]) for d in device["capture_devices"]]
    groups = {apple_names.device_name(k, language, system): v for k, v in (device.get("capture_groups") or {}).items()}
    return {**device, "capture_devices": devices, "default_speaker_label": apple_names.default_word(language, system),
            **({"capture_groups": groups} if groups else {})}  # fmt: skip


def device_env(device: dict[str, Any], features: Collection[str] = ()) -> dict[str, str]:
    """Patches 0011-0015's parameters for a device's surface (lds.devicelab.engines.webkit_device), and 0026-0031's,
    0043's and 0044's where the prefix has them (`features`); a key it lacks stays stock."""
    out: dict[str, str] = {
        PATCH_FEATURES[feature]: value
        for key, (on, feature, value) in DEVICE_PATCHES.items()
        if device.get(key) == on and feature in features
    }
    if device.get("coretext") == "ios" and "coretext_ios" in features:  # 0183
        out["LDS_CORETEXT"] = "ios"
    if (library := device.get("math_library")) in (MATH_LIBRARY, APPLE_MATH) and "math_library" in features:
        out["JSC_ldsMathLibrary"] = library if "math_library_apple" in features else MATH_LIBRARY
    if not (MAC or WINDOWS) and "partitioned_cookies" in features and device.get("partitioned_cookies"):
        out["LDS_PARTITIONED_COOKIES"] = "1"
    if not (MAC or WINDOWS) and "external_texture" in features and device.get("external_texture"):
        out["LDS_EXTERNAL_TEXTURE"] = "1"
    if "safari272" in features:
        if device.get("safari_platform"):
            out["JSC_ldsSafari"] = "true"
        if "LDS_SAFARI_RTC" in out and device.get("rtc_reference_time"):
            out["LDS_SAFARI_RTC"] = "27.2"
    if "LDS_SAFARI_RTC" in out and "safari_rtc_codecs" in features and (lists := device.get("webrtc_codecs")):
        out["LDS_WEBRTC_CODECS"] = "\n".join(f"{key}={','.join(values)}" for key, values in lists.items())
    if "safari_platform" in features and device.get("safari_platform") in ("mac", "iphone", "ipad"):
        out["LDS_SAFARI_PLATFORM"] = device["safari_platform"]
        if "focus_colors" in features:
            for scheme in ("light", "dark"):
                color = (device.get("focus_colors") or {}).get(scheme)
                if isinstance(color, str) and re.fullmatch("[0-9a-fA-F]{8}", color):
                    out[f"LDS_FOCUS_{scheme.upper()}"] = color
    if "safari27" in features:
        selected = _safari_features(device)
        native = [
            ("+" if enabled else "-") + key
            for key, enabled in sorted(selected.items())
            if key.startswith("Native") and key != "NativeZip"
        ]
        if native:
            out["LDS_SAFARI_KEYS"] = ",".join(native) + ","
        if device.get("safari27") in ("ios", "mac"):
            out["LDS_SAFARI_27"] = str(device["safari27"])
            out["JSC_ldsSafari27"] = "true"
        if "NativeZip" in selected:
            out["JSC_ldsIteratorZip"] = str(selected["NativeZip"]).lower()
        if device.get("nan") == "arm":
            out["JSC_ldsArmRelaxedSIMD"] = "true"
    if device.get("fingerprinting_protections") == "ios" and "fingerprinting_protections_ios" in features:  # 0103
        out["LDS_FINGERPRINTING_PROTECTIONS"] = "ios"
    if device.get("apple_pay") in APPLE_PAY and "apple_pay" in features:  # 0043: canMakePayments()'s answer
        out["LDS_APPLE_PAY"] = str(device["apple_pay"])
    touch_events = device.get("touch_events")
    if touch_events is None and (platform := device.get("safari272") or device.get("safari27")) in ("ios", "mac"):
        touch_events = platform == "ios"
    if touch_events is False:  # 0011: Safari on macOS has no Touch Events API
        out["LDS_TOUCH_EVENTS"] = "none"
    elif touch_events is True:  # mac 0022: the Cocoa port's are off unless asked (GTK: stock, present)
        out["LDS_TOUCH_EVENTS"] = "touch"
    if avail := device.get("avail"):  # 0012
        out["LDS_SCREEN_AVAIL"] = ",".join(str(int(avail[k])) for k in ("left", "top", "width", "height"))
    if device.get("color_gamut") == "p3":
        out["LDS_COLOR_GAMUT"] = "p3"
    if device.get("dynamic_range") == "high":
        out["LDS_DYNAMIC_RANGE"] = "high"
    if orientation := device.get("orientation"):
        out["LDS_SCREEN_ORIENTATION"] = f"{orientation['type']},{int(orientation.get('angle') or 0)}"
    if device.get("gesture_events") in ("ios", "mac"):  # 0013
        out["LDS_GESTURE_EVENTS"] = str(device["gesture_events"])
    if device.get("device_orientation") == "ios":  # 0014
        out["LDS_DEVICE_ORIENTATION"] = "ios"
    if device.get("mobile"):  # 0015
        out["LDS_MOBILE_VIEWPORT"] = "1"
    if safe := device.get("safe_area"):
        out["LDS_SAFE_AREA_INSETS"] = ";".join(f"{fit}:{','.join(str(int(v)) for v in safe[fit])}"
                                               for fit in ("auto", "cover"))  # fmt: skip
    if types := device.get("media_types"):  # 0033
        out["LDS_MEDIA_TYPES"] = str(types)
        if "mp4a.40" in out["LDS_MEDIA_TYPES"] and plays_usac():  # every Safari since iOS 13 plays xHE-AAC
            out["WEBKIT_GST_CAN_PLAY_USAC"] = "true"
    if types := device.get("media_encode_types"):
        out["LDS_MEDIA_ENCODE_TYPES"] = str(types)
    if types := device.get("media_source_types"):  # 0104
        out["LDS_MEDIA_SOURCE_TYPES"] = str(types)
    if device.get("apple_css") in ("ios", "mac") and "safari_recorder" in features:  # 0061: Safari's recorder
        out["LDS_MEDIA_RECORDER"] = "safari"
        out["GST_PLUGIN_FEATURE_RANK"] = "avenc_aac:primary"  # its AAC encoder (gst-libav's, rank none by default)
    if device.get("eme") == "fairplay":  # 0034
        out["LDS_EME"] = "fairplay"
    if isinstance(quota := device.get("storage_quota"), int) and quota > 0:  # 0035
        out["LDS_STORAGE_QUOTA_BYTES"] = str(quota)
    if header := device.get("accept_language"):
        out["LDS_ACCEPT_LANGUAGE"] = str(header)
    if device.get("apple_css") in ("ios", "mac"):  # 0036
        out["LDS_APPLE_CSS"] = str(device["apple_css"])
    if device.get("render_theme") in ("ios", "mac"):  # 0037
        out["LDS_RENDER_THEME"] = str(device["render_theme"])
    if device.get("raster") == "apple":  # 0038; Device Lab's host raster class keeps Skia's own code paths
        if not device.get("host_raster"):
            out["LDS_SKIA_PORTABLE"] = "1"
        out["LDS_TEXT_RENDERING"] = "apple"
    devices = [d for d in device.get("capture_devices") or [] if d[0] != "speaker" or "capture_speakers" in features]
    if devices and "capture_files" in features:  # 0056: [(kind, label, facing or ""[, MJPEG file]), ...]: a camera
        modes = iter(device.get("camera_modes") or [])  # with a file plays it (portable); 0062: each camera's modes
        controls = iter(device.get("camera_controls") or [])  # 0079: each camera's controls (Device Lab)
        listed = []
        for d in devices:
            item = {"kind": d[0], "label": d[1], "facing": d[2], **({"file": d[3]} if len(d) > 3 and d[3] else {})}
            if d[0] == "microphone" and str(item.get("file", "")).endswith(".ring") and "audio_live" in features:
                item["live"] = item.pop("file")  # 0063: LDS's AudioRing (lds.media.audio), a live source
            if (g := (device.get("capture_groups") or {}).get(d[1])) is not None and "capture_groups" in features:
                item["group"] = str(g)  # 0075: a speaker of a microphone's group shares its groupId
            m = next(modes, None) if d[0] == "camera" else None
            if m and "camera_modes" in features:
                item |= {"formats": m["modes"], **{k: m[k] for k in CAMERA_MODE_KEYS if k in m}}
            c = next(controls, None) if d[0] == "camera" else None
            if c and "camera_controls" in features:
                item["controls"] = c
            listed.append(item)
        out["LDS_CAPTURE_LIST"] = _b64(listed)
    elif devices:  # 0039: [(kind, label, facing or ""), ...], the mock source's test pattern; no speakers
        cams = ";".join(":".join(x for x in d[:3] if x) for d in devices if d[0] != "speaker")
        out["LDS_CAPTURE_DEVICES"] = cams or "none"  # "none": an empty mock list, never this host's own devices
    elif "capture_devices" in features:  # no capture device: an empty mock list, never this host's cameras and mics
        out["LDS_CAPTURE_DEVICES"] = "none"
    if (word := device.get("default_speaker_label")) and any(d[0] == "speaker" for d in devices):
        out["LDS_DEFAULT_SPEAKER_LABEL"] = str(word)  # 0060: WebKit's own word otherwise is English
    if (voices := device.get("speech_voices")) is not None:  # 0041: [{name, lang, local, default[, uri]}], [] none
        out["LDS_SPEECH_VOICES"] = _b64([{k: v for k, v in x.items() if v is not None} for x in voices])
    if device.get("hls"):  # WebKitGTK's own switch: canPlayType and playback of HLS (application/vnd.apple.mpegurl)
        out["WEBKIT_GST_ENABLE_HLS_SUPPORT"] = "1"
    if isinstance(stack := device.get("js_stack_bytes"), int) and stack > 0:  # JSC's own option, every library
        out["JSC_maxPerThreadStackUsage"] = str(stack)  # the device's JS stack: how deep a recursion goes
    if (bars := device.get("large_viewport")) and "large_viewport" in features:  # 0242: 100lvh is 100svh and the bars
        out["LDS_LARGE_VIEWPORT"] = "x".join(f"{n:g}" for n in bars)
    if (ids := device.get("crios_scripts")) and "crios_globals" in features:  # 0051: Chrome for iOS's feature ids
        out["LDS_CRIOS_SCRIPTS"] = ",".join(ids)
    if answers := device.get("webauthn"):  # 0042: {uvpaa, conditional, hybrid[, capabilities]}, Chromium 0048's
        out["LDS_WEBAUTHN"] = _b64(answers)
    if (grid := device.get("media_grid")) and "safari_media_capabilities" in features:  # 0123
        out["LDS_MEDIA_GRID"] = ",".join(f"{row}={cells}" for row, cells in sorted(grid.items()))
    if (decoders := device.get("image_decoders")) and "extra_image_decoders" in features:  # 0119
        out["LDS_IMAGE_DECODERS"] = str(decoders)
    if device.get("hyphenation") == "safari" and "safari_hyphenation" in features and (p := prefix()):  # 0122
        # the build's own dictionaries; without them no word is hyphenated, never by this host's
        out["LDS_HYPHENATION_DIR"] = str(p / "share" / "hyphen")
        out["LDS_HYPHENATION_LOCALES"] = SAFARI_HYPHENATION_LOCALES
    return out


def mac_media_dir(procenv: dict[str, str], where: Path) -> None:
    """mac/0029: the session's capture files in one directory the sandboxed web and GPU processes may read
    (LDS_MEDIA_DIR): each camera's file or ring and microphone's WAV linked there (a ring stays live: the same file;
    another file system gets a copy) and LDS_CAPTURE_LIST naming them there."""
    if not (value := procenv.get("LDS_CAPTURE_LIST")):
        return
    listed = json.loads(base64.b64decode(value))
    where.mkdir(parents=True, exist_ok=True)
    for i, item in enumerate(listed):
        for key in ("file", "live"):
            if (source := Path(str(item.get(key) or ""))).is_file():
                target = where / f"{i}-{source.name}"
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copy2(source, target)
                item[key] = str(target)
    procenv["LDS_CAPTURE_LIST"] = _b64(listed)
    procenv["LDS_MEDIA_DIR"] = str(where.resolve())


def _b64(doc: Any) -> str:
    """A JSON parameter as the patches read it: base64 of its UTF-8 text."""
    return base64.b64encode(json.dumps(doc, ensure_ascii=False).encode()).decode()


def webgl_env(webgl: dict[str, Any]) -> dict[str, str]:
    """Patch 0017's, 0018's precision and 0019's parameters for the device's WebGL surface
    (lds.devicelab.engines.webkit_surface); a key it lacks stays stock."""
    out: dict[str, str] = {}
    if webgl.get("workers"):  # 0017; _launch turns AllowWebGLInWorkers on with it
        out["LDS_WEBGL_IN_WORKERS"] = "1"
    precision = webgl.get("precision") or {}
    if set(precision) == set(PRECISIONS):  # 0018: all twelve formats, or none
        out["LDS_WEBGL_PRECISION"] = ";".join(f"{k}={','.join(str(int(v)) for v in precision[k])}" for k in PRECISIONS)
    if webgl.get("translated_source") == "msl":  # 0019 reads only this value
        out["LDS_WEBGL_TRANSLATED_SOURCE"] = "msl"
    return out


def caps_env(caps: dict[str, Any]) -> dict[str, str]:
    """Patch 0018's parameters for env.webgl_caps (schemas.environment.WebGLCaps): the allow-lists (an empty one is
    "none", which no extension is called), WebGL 2 off, the lowered limits."""
    out: dict[str, str] = {}
    for key, var in (("ext1", "LDS_WEBGL_EXTENSIONS"), ("ext2", "LDS_WEBGL2_EXTENSIONS")):
        if caps.get(key) is not None:
            out[var] = ",".join(caps[key]) or "none"
    if caps.get("webgl2") is False:
        out["LDS_WEBGL2_DISABLED"] = "1"
    own = {k: v for k, v in (caps.get("limits") or {}).items() if k not in EXT_PARAM_LIMITS}  # Chromium's 0020 only
    if limits := {**own, **(caps.get("webkit_limits") or {})}:
        out["LDS_WEBGL_LIMITS"] = ",".join(f"{k}={int(v)}" for k, v in sorted(limits.items()))
    return out


def webgpu_env(caps: dict[str, Any], ident: dict[str, Any]) -> dict[str, str]:
    """Patch 0068's parameters, Chromium patch 0028's document (--lds-webgpu-caps) as WebKit reads it: env.webgpu_caps'
    allow-list ("none": an empty one, which no feature is called) and limits (lowered, an alignment raised), and a
    device identity's GPUAdapterInfo name (WebKit takes its first word for all four fields; its own "apple" is not
    passed). getPreferredCanvasFormat() is WebKit's own bgra8unorm, as Safari's: no parameter."""
    out: dict[str, str] = {}
    if caps.get("features") is not None:
        out["LDS_WEBGPU_FEATURES"] = ",".join(caps["features"]) or "none"
    if limits := caps.get("limits"):
        out["LDS_WEBGPU_LIMITS"] = ",".join(f"{k}={int(v)}" for k, v in sorted(limits.items()))
    info = (ident.get("webgpu") or {}) if ident.get("mode") == "device" else {}
    name = next((str(info[k]) for k in ("vendor", "architecture", "device", "description") if info.get(k)), "")
    if name and name != SAFARI_WEBGPU["vendor"]:
        out["LDS_WEBGPU_ADAPTER"] = name
    return out


def swiftshader_env(env: dict[str, Any]) -> dict[str, str]:
    """The prefix's SwiftShader as the device's GPU class, its WebGPU adapter (build.sh: the LDS Chromium series'
    SwiftShader patches, which read these as Chromium's GPU process exports --lds-swiftshader*): its raised limits
    (0023, 0029; with native/webkit/swiftshader 0001 16 descriptor sets) and features (0025, 0054, 0055), which
    LDS_WEBGPU_LIMITS and LDS_WEBGPU_FEATURES then lower to the device's; an Apple GPU's math (0027 math_precise: sin,
    cos and tan to about 2^-24) and 8-bit filtering weights, unless the profile chose otherwise (env.webgl_render);
    the device's worker threads (0072: env.hardware_concurrency, at most 16)."""
    r = env.get("webgl_render") or {}
    items = ([] if r.get("math") is False else ["math_precise"]) + (["tan_rcp12"] if r.get("tan_rcp") else [])
    bits = 8 if r.get("filter_bits") is None else int(r["filter_bits"])
    if bits:
        items.append(f"filter{bits}{'floor' if r.get('filter_floor') else ''}")
    out = {"LDS_SWIFTSHADER_LIMITS": "1", "LDS_SWIFTSHADER_EXT": "1", "LDS_SWIFTSHADER_RENDER": ",".join(items)}
    if (threads := env.get("hardware_concurrency")) and isinstance(threads, int) and threads >= 1:
        out["LDS_SWIFTSHADER_THREADS"] = str(min(threads, 16))
    return out


# WebKitSettings identifiers (UnifiedWebPreferences.yaml without the trailing "Enabled").
# Release defaults apply only where the capture has no matching name.
SAFARI273_KEYS = (
    "ExplicitResourceManagement", "CSSCornerShape", "CSSObjectViewBox", "NativeUserSelect", "NativeLines",
    "NativeQuota", "HeadingOffset", "LdsGPC", "CSSTextDecorationInset", "CSSWhiteSpaceTrim", "CSSWrapInside",
    "CloseWatcher", "Temporal", "CSSFunctionAtRule", "IndexedDBGetAllRecordsAndGetAllOptions", "OriginAgentCluster",
    "ImportDefer", "PopoverHint", "SVGExternalResources", "MetaViewportInteractiveWidget",
)  # fmt: skip
# Safari 27.2 (an iPhone) had these and none of the next; Safari 27.3 (a Mac) has both.
SAFARI272_MEMBERS = (
    "AltitudeAngle", "AzimuthAngle", "CanvasColorSpace", "CaptionDisplaySettings", "EnableElementCurrentCSSZoom",
    "InputTypeColorEnhancements", "LdsPayStyle", "MediaSessionCaptureToggleAPI",
    "PrivateClickMeasurementFraudPrevention", "SupportHDRDisplay", "SwitchControl",
)  # fmt: skip
SAFARI273_MEMBERS = (
    "IteratorChunking", "IteratorIncludes", "IteratorJoin", "IntlEraMonthcode", "WasmMemory64",
    "CSSFontFaceMetricOverrideDescriptors", "TrackConfiguration", "NativeGPUError", "NativeGPUView", "NativeSubgroups",
    "LdsDuplex", "LdsRemoveTrack", "NativeZip", "LdsHyphenateChars", "NativeConditions", "NativeHighlights",
    "NativeTransition", "NativePrecommit", "NativeTransportWriter", "NativeTransportExport",
    "NativeResponseHeaders", "NativeTransportOverride", "NativeBufferedDatagrams", "NativeImageDecoder",
)  # fmt: skip


WEBRTC_CODEC_PREFERENCES = {"webrtc_h265": "WebRTCH265Codec", "webrtc_vp9_profile2": "WebRTCVP9Profile2Codec"}
# WebAssembly's stock preferences a capture's cpu.wasm_features answers (engines.wasm_preferences)
WASM_PREFERENCES = ("WasmMemory64", "WasmMultiMemory", "WasmRelaxedSIMD", "WasmJSTypes")


def _safari_features(device: dict[str, Any]) -> dict[str, bool]:
    modern = device.get("safari27") in ("ios", "mac")
    platform = device.get("safari272") or device.get("safari27")
    selected: dict[str, bool] = {}
    if platform or device.get("render_theme") in ("ios", "mac"):
        selected.update(dict.fromkeys((*SAFARI273_KEYS, *SAFARI273_MEMBERS), modern))
        selected["NativeSVG"] = not modern
        selected.update(WasmMultiMemory=modern, WasmRelaxedSIMD=modern, WasmJSTypes=not modern)
        selected["LdsTapHighlight"] = modern or (platform or device.get("render_theme")) == "ios"
    if platform in ("ios", "mac"):
        selected.update(
            RemotePlayback=True,
            MediaSessionCoordinator=platform == "mac",
            MediaSessionPlaylist=modern and platform == "mac",
            EnvironmentMediaWorker=True,
            EnvironmentLegacyKeys=True,
            NativeBrowserReadonly=True,
            WebTransport=True,
            MediaStreamTrackProcessing=True,
            ModelElement=modern or platform == "ios",
            NativeTouchGeometry=platform == "ios",
            NativeTouchGesture=platform == "ios",
            NotificationEvent=platform == "mac",
            NativePayError=True,
            NativePaySetup=True,
            NativeDigital=True,
            NativeAuth=True,
            NativeAssertion=True,
            NativeAttestation=True,
            NativeAutocorrect=True,
            NativeWriting=True,
            NativeCapitalize=platform == "ios",
            EnterKeyHint=True,
            CSSFontVariantEmoji=False,
            NativeFitTolerance=True,
            NativeOldFontTech=not modern,
            CSSIfFunction=modern,
            PrivateClickMeasurement=not modern,
        )
        selected.update(dict.fromkeys(SAFARI272_MEMBERS, True))
    if device.get("safari_platform"):
        selected["LdsPayStyle"] = True
    if modern:
        selected["SourceBufferChangeType"] = True
    known = {feature for _obj, _name, feature in KEY_FEATURES}
    selected.update({k: bool(on) for k, on in (device.get("key_features") or {}).items() if k in known})
    selected.update({k: bool(on) for k, on in (device.get("wasm_features") or {}).items() if k in WASM_PREFERENCES})
    if selected.get(WEBTRANSPORT) and sys.platform.startswith("linux"):
        selected["NativeTransportTimeout"] = True
    return selected


def device_switches(device: dict[str, Any], have: Collection[str] = ()) -> tuple[set[str], dict[str, bool]]:
    """(build features, stock WebKit preferences) a device's surface switches on: DeviceOrientationEvent where Safari
    has it, with requestPermission on iOS; window.orientation on iOS; screen.orientation where it was captured; and
    Safari's API set: Gamepad, speech synthesis and iOS's CSS where the prefix has them (`have`), Notification,
    PushManager and webkitSpeechRecognition as the device has them (stock preferences), the APIs of KEY_FEATURES
    as its captured global names show them, and WebGPU where the device had an adapter and the prefix has Dawn's."""
    features: set[str] = {f for f in ("gamepad", "speech_synthesis", "webgpu") if device.get(f) and f in have}
    if device.get("ios_css"):
        features |= set(IOS_CSS) & set(have)
    prefs: dict[str, bool] = {
        pref: bool(device[key])
        for key, pref in (
            ("notifications", NOTIFICATIONS),
            ("push", PUSH),
            ("speech_recognition", SPEECH_RECOGNITION),
            ("managed_media_source", MANAGED_MEDIA_SOURCE),
        )
        if isinstance(device.get(key), bool)
    }
    # UnifiedWebPreferences.yaml:4330,4363 enables month and week on iOS and GTK only.
    if device.get("render_theme") == "mac":
        prefs.update(InputTypeMonth=False, InputTypeWeek=False)
    elif device.get("render_theme") == "ios":
        # UnifiedWebPreferences.yaml:2522-2534. A single value, without editable components.
        prefs.update(InputTypeMonth=True, InputTypeWeek=True, DateTimeInputsEditableComponents=False)
    if (platform := device.get("safari_platform")) in ("mac", "iphone", "ipad"):
        if "safari_push" in have:
            prefs["DeclarativeWebPush"] = device.get("declarative_push", True)
        prefs.update(
            TabsToLinks=bool(device.get("tabs_to_links")),
            LegacyWebRTCOfferOptions=False,
            CSSTextTransformMathAuto=False,
            CoreMathML=False,
            TextAreasAreResizable=platform == "mac",
            ServiceWorkerInstallEvent=True,
            FileSystem=True,
            AccessHandle=True,
            FileSystemHandleSerialization=True,
            InlineMediaPlaybackRequiresPlaysInlineAttribute=platform == "iphone",
            MediaDataLoadsAutomatically=platform != "iphone",
        )
        if platform == "iphone" and sys.platform == "linux":
            # Allow the video presentation path even when the document API is hidden.
            prefs["VideoFullscreenRequiresElementFullscreen"] = True
    if device.get("device_orientation") in ("ios", "w3c"):
        features.add("device_orientation")
        if device["device_orientation"] == "ios":
            prefs[ORIENTATION_PERMISSION] = True
    if device.get("orientation_events"):
        features.add("orientation_events")
    if device.get("orientation"):
        prefs[SCREEN_ORIENTATION] = True
    if device.get("eme") == "fairplay":  # 0034's key system needs WebKit's EME API
        features.add("encrypted_media")
    if device.get("storage_api"):  # Safari's StorageManager (0035 sets its quota)
        prefs.update(dict.fromkeys(STORAGE_API, True))
    if device.get("audio_gesture"):
        prefs[AUDIO_GESTURE] = True
    if "capture_speakers" in have and any(d[0] == "speaker" for d in device.get("capture_devices") or []):
        prefs.update(dict.fromkeys(SPEAKERS, True))  # 0059: enumerateDevices lists the device's speakers
    if "safari27" in have:
        selected = _safari_features(device)
    else:
        known = {f for _, _, f in STOCK_KEY_FEATURES}
        selected = {k: bool(on) for k, on in (device.get("key_features") or {}).items() if k in known}
    if "media_source_workers" in have and selected.get("EnvironmentMediaWorker"):
        features.add("media_source_workers")
    if "legacy_encrypted_media" in have and selected.get("EnvironmentLegacyKeys"):
        features.add("legacy_encrypted_media")
    for name, enabled in selected.items():
        if not name.startswith(("Native", "Environment")):
            prefs[name] = enabled
    if device.get("canvas_color_space") and "canvas_color_space" in have:  # 0118: Display P3 canvas colorSpace
        prefs["CanvasColorSpace"] = True
    for key, preference in WEBRTC_CODEC_PREFERENCES.items():
        if key in device:  # by the device's release; a session without one is a current Safari's (_launch)
            prefs[preference] = device[key] is True
    if sys.platform != "darwin" and not ("safari_transport" in have and selected.get("NativeTransportTimeout")):
        prefs[WEBTRANSPORT] = False
    return features, prefs


class WebKitUnavailable(RuntimeError):
    """The WebKit backend is not usable on this host (no LDS-patched WebKitGTK / virtual display)."""


# Safari's generic font families (WebKit's Cocoa defaults, UnifiedWebPreferences.yaml) as WebKitSettings properties:
# (property, the iOS family, the macOS family, the CSS generic used when that family is not in the session's font set)
SAFARI_FONTS = (
    ("default-font-family", "Times", "Times", "serif"),
    ("serif-font-family", "Times", "Times", "serif"),
    ("sans-serif-font-family", "Helvetica", "Helvetica", "sans-serif"),
    ("monospace-font-family", "Courier", "Courier", "monospace"),
    ("cursive-font-family", "Snell Roundhand", "Apple Chancery", "cursive"),
    ("fantasy-font-family", "Papyrus", "Papyrus", "fantasy"),
    ("pictograph-font-family", "AppleColorEmoji", "Apple Color Emoji", "serif"),
)
SAFARI_SIZES = {"default-font-size": 16, "default-monospace-font-size": 13}  # Safari's (also WebKitGTK's) defaults
GENERICS = ("serif", "sans-serif", "monospace", "cursive", "fantasy")
FONT_DIRS = fontconfig.SYSTEM_FONT_DIRS  # the system's font files, without /etc/fonts' rules (a closed set picks)


def font_settings(env: dict[str, Any], families: list[str]) -> dict[str, Any]:
    """WebKitSettings for Safari's generic families and sizes: Safari's family where the session's font set has it
    (Apple fonts only from the user's own files, the font library), else the CSS generic it stands for, which the
    session's fontconfig resolves within the set."""
    ios = any(k in f"{env.get('platform') or ''} {env.get('user_agent') or ''}" for k in ("iPhone", "iPad", "iPod"))
    have = {f.casefold() for f in families}
    out: dict[str, Any] = {}
    for prop, on_ios, on_mac, generic in SAFARI_FONTS:
        family = on_ios if ios else on_mac
        out[prop] = family if family.casefold() in have else generic
    return {**out, **SAFARI_SIZES}


# Windows' own fonts metric-compatible with Safari's families, and its families for the CSS generics (WebKit's defaults)
WINDOWS_FOR_SAFARI = {"Times": "Times New Roman", "Helvetica": "Arial", "Courier": "Courier New",
                      "AppleColorEmoji": "Segoe UI Emoji", "Apple Color Emoji": "Segoe UI Emoji"}  # fmt: skip
WINDOWS_GENERIC = {"serif": "Times New Roman", "sans-serif": "Arial", "monospace": "Courier New",
                   "cursive": "Comic Sans MS", "fantasy": "Impact"}  # fmt: skip


def windows_families() -> list[str]:
    """The font families installed on this Windows machine (the registry's font list, for every user and this one)."""
    if sys.platform != "win32":
        return []
    import winreg

    names: set[str] = set()
    key = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        with contextlib.suppress(OSError), winreg.OpenKey(root, key) as k:
            for i in itertools.count():
                try:
                    name = winreg.EnumValue(k, i)[0]
                except OSError:
                    break
                for part in name.split(" (")[0].split(" & "):  # "Cambria & Cambria Math (TrueType)"
                    names.add(part.strip())
    return sorted(names)


def windows_font_settings(env: dict[str, Any], families: list[str]) -> dict[str, Any]:
    """font_settings on Windows: Safari's family where this machine has it, else Windows' metric-compatible one where it
    has that, else Windows' family for the CSS generic it stands for (no fontconfig resolves a generic name here)."""
    ios = any(k in f"{env.get('platform') or ''} {env.get('user_agent') or ''}" for k in ("iPhone", "iPad", "iPod"))
    have = {f.casefold() for f in families}
    out: dict[str, Any] = {}
    for prop, on_ios, on_mac, generic in SAFARI_FONTS:
        family = on_ios if ios else on_mac
        local = WINDOWS_FOR_SAFARI.get(family, "")
        out[prop] = family if family.casefold() in have else local if local.casefold() in have else WINDOWS_GENERIC.get(
            generic, generic)  # fmt: skip
    return {**out, **SAFARI_SIZES}


def windows_fontconfig() -> bool:
    """Windows: the prefix's Skia takes fontconfig and FreeType, as GTK's (win/0021: USE_SKIA_FONTCONFIG), so a session
    has GTK's closed font set (FONTCONFIG_FILE); a prefix without it shows this host's fonts (windows_font_settings)."""
    data = manifest(where)[0] if WINDOWS and (where := prefix()) else None
    return bool(data and data.get("fontconfig"))


def mac_session_families(env: dict[str, Any]) -> list[str]:
    """The Cocoa port's closed font set (mac/0012's LDS_FONT_FAMILIES): the profile's families (else macOS's preset,
    as session_fonts gives one) and Safari's generic families, which every Apple device has; a family this Mac lacks
    finds no font, as on a device without it (no alias: Cocoa has no fontconfig)."""
    from lds.services.font_presets import PRESETS

    families = list((env.get("fonts") or {}).get("families") or [])
    if not families:
        families = list(next(p["families"] for p in PRESETS if p["id"] == "macos"))
    families += list((env.get("fonts") or {}).get("aliases") or {})  # mac/0038's names answered by another family
    ios = any(k in f"{env.get('platform') or ''} {env.get('user_agent') or ''}" for k in ("iPhone", "iPad", "iPod"))
    return list(dict.fromkeys([*families, *(on_ios if ios else on_mac for _p, on_ios, on_mac, _g in SAFARI_FONTS)]))


def mac_font_files(env: dict[str, Any], font_dir: Path | None) -> dict[str, str]:
    """The Cocoa port's font files (mac/0038's LDS_FONT_DIR and LDS_FONT_FILES): the font library's files of an Apple
    identity's OS (macOS's: an import's tag or the file's own Apple marks), which the web process registers for itself,
    so a family this Mac lacks (another macOS's Kefa III, the downloadable Songti SC and "... MN" families) draws from
    the device's files, as GTK's and Windows' sessions take them through fontconfig; none for another OS's identity or
    without such files. Blocking."""
    from lds.devicelab.fonts import env_platform, platforms  # not at the top: lds.devicelab imports this module

    if font_dir is None or env_platform(env) != "macos":
        return {}
    names = [n for n, (plat, _how) in platforms(font_dir).items() if plat == "macos"]
    return {"LDS_FONT_DIR": str(font_dir.resolve()), "LDS_FONT_FILES": _b64(names)} if names else {}


def _fc_match(conf: Path | None, home: Path, generics: tuple[str, ...]) -> dict[str, str]:
    """The family fontconfig picks for each generic under `conf` (None: the host's own configuration)."""
    patterns = {g: g.replace("-", r"\-") for g in generics}  # fc-match's "-" starts a size: "sans-serif" was "sans"
    if WINDOWS:  # no fc-match: the prefix's fontconfig library answers (lds.platform.fontconfig)
        env = {"FONTCONFIG_FILE": str(conf)} if conf else None
        found = {
            g: fontconfig.emulate(["fc-match", "-f", "%{family[0]}", p], env)[1].strip() for g, p in patterns.items()
        }
        return {g: f for g, f in found.items() if f}
    fc = shutil.which("fc-match")
    if not fc:  # the session's font set is resolved with it: without it, it would be empty or open
        raise RuntimeError("fontconfig's fc-match is not installed (apt install fontconfig)")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home)}  # no fontconfig of the service user
    if conf:
        env["FONTCONFIG_FILE"] = str(conf)
    out: dict[str, str] = {}
    for g, p in patterns.items():
        r = subprocess.run([fc, "-f", "%{family[0]}", p], capture_output=True, text=True, env=env, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            out[g] = r.stdout.strip()
    return out


def apple_system_family(families: list[str]) -> str:
    """The family Safari's system font is in the session's font set: SF Pro (the user's own font files), else the
    sans-serif generic, which resolves within the set."""
    have = {f.casefold(): f for f in families}
    for name in ("SF Pro", "SF Pro Text", ".SF NS", "SF Pro Display", "System Font"):
        if name.casefold() in have:
            return have[name.casefold()]
    return "sans-serif"


def font_caches(tmp: Path, rules: str = "") -> tuple[Path, ...]:
    """A session's fontconfig caches: its own, then the system's (Linux); on Windows LDS's own cache of the system's
    fonts first (no system cache there: each session would scan Windows' fonts again), then the session's. With scan
    `rules` (fontconfig_scan: they rename families in the cache) one of their own instead: on Windows LDS's per rule
    set, on Linux the session's, without the system's (its faces keep every name)."""
    digest = hashlib.sha256(rules.encode()).hexdigest()[:16] if rules else ""
    if WINDOWS:
        lds = Path(os.environ.get("LOCALAPPDATA") or tmp) / "lds"
        return lds / (f"fontconfig-{digest}" if digest else "fontconfig"), tmp / "fontconfig"
    # shortcut: a Linux session scans the system's fonts once more (0.3 s for 900 files here); a cache shared by
    # sessions would need a read-only bind, built before the launch: upgrade on hosts with many fonts
    return (tmp / "fontconfig" / digest,) if digest else (tmp / "fontconfig", Path("/var/cache/fontconfig"))


def _installed_families(font_dir: Path | None, tmp: Path, reject: list[Path] | None = None) -> set[str]:
    """The families of this host's font directories and the library (but `reject`: another OS's files), scanned
    without /etc/fonts' rules."""
    from lds.devicelab.fonts import parse_families  # not at the top: lds.devicelab imports this module

    dirs = [*FONT_DIRS, *([str(font_dir)] if font_dir else [])]
    conf = tmp / "fonts-inventory.conf"
    conf.write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n<fontconfig>\n'
        + "".join(f"  <dir>{escape(d)}</dir>\n" for d in dirs)
        + "".join(f"  <cachedir>{escape(str(c))}</cachedir>\n" for c in font_caches(tmp))
        + reject_files(reject or [])
        + "</fontconfig>\n",
        encoding="utf-8",
    )
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp), "FONTCONFIG_FILE": str(conf)}
    try:
        if WINDOWS or not shutil.which("fc-list"):  # the prefix's fontconfig library answers (lds.platform.fontconfig)
            return parse_families(fontconfig.emulate(["fc-list", "--format", "%{family}\n"], env)[1])
        out = subprocess.run(["fc-list", "--format", "%{family}\n"], capture_output=True, text=True, env=env,
                             timeout=60).stdout  # fmt: skip
        return parse_families(out)
    finally:
        conf.unlink()


def session_fonts(
    env: dict[str, Any], font_dir: Path | None, tmp: Path, *, apple: bool = False
) -> tuple[list[str], str]:
    """(families, fontconfig file) of a session: a closed fontconfig with only the profile's font set (or, when it
    has none, macOS's preset as font_presets.identity_fonts gives a Chromium profile: a family this host lacks drawn
    by its nearest installed one under its own name, no family of this host by its name), no /etc/fonts rules
    (no distribution aliases such as Bitstream Vera -> DejaVu) and no user configuration. Generic families resolve
    within the set as the host's own rules order it (fc-match on the open configuration). `apple`: Safari's system
    font names (APPLE_SYSTEM_FAMILIES, patch 0036) alias the device's system font (apple_system_family)."""
    from lds.devicelab.fonts import env_platform, foreign_files  # not at the top: lds.devicelab imports this module

    reject = foreign_files(font_dir, env_platform(env))  # the library's files of another OS than the identity's
    fonts = env.get("fonts") or {}
    families, aliases = list(fonts.get("families") or []), dict(fonts.get("aliases") or {})
    if not families:
        from lds.services.font_presets import PRESETS, font_key, similar_substitutions

        installed = _installed_families(font_dir, tmp, reject)
        preset = next(p["families"] for p in PRESETS if p["id"] == "macos")
        subs = {f: t for f, (t, _how) in similar_substitutions(preset, installed).items()}
        have = {font_key(f) for f in installed}
        families = [f for f in preset if font_key(f) in have or f in subs]
        aliases = {**subs, **aliases}
    if apple:  # SF: a family of the set, or the hidden target of Device Lab's -apple-system alias
        system = apple_system_family([*families, *aliases.values()])
        aliases = {**dict.fromkeys(APPLE_SYSTEM_FAMILIES, system), **aliases}
        have = {f.casefold() for f in families}
        aliases = {**{g: t for g, t in APPLE_DESIGN_FAMILIES.items() if t.casefold() in have}, **aliases}
    if not families:  # WebKitGTK aborts without any font (FontCache::lastResortFallbackFont)
        raise RuntimeError("this host has no font for the WebKit session (fc-match found none)")
    fallback = [f for f in fonts.get("fallback") or [] if isinstance(f, str)]  # hidden fallback fonts (FontSet)
    accept = list(dict.fromkeys([*families, *aliases.values(), *fallback]))
    from lds.devicelab.fonts import digests  # not at the top: lds.devicelab imports this module

    pinned = [FontFace.model_validate(f) for f in fonts.get("faces") or []]  # the device's faces
    faces = face_files(pinned, font_dir, digests(font_dir) if pinned and font_dir else {})
    # a set of the library's files alone (FontSet.library_only: a device of another OS): none of this host's fonts
    only = bool(fonts.get("library_only")) and font_dir is not None
    open_conf = tmp / "fonts-open.conf"
    conf_text = fontconfig_conf(families, font_dir, aliases, faces=faces, fallback=fallback, library_only=only,
                                reject=reject)  # fmt: skip
    open_conf.write_text(conf_text, encoding="utf-8")
    generics = _fc_match(open_conf, tmp, GENERICS)
    open_conf.unlink()
    if pinned and not generics:
        raise RuntimeError("none of the profile's font faces is installed on this machine")
    dirs = [str(font_dir)] if only else [*FONT_DIRS, *([str(font_dir)] if font_dir else [])]

    def alias(name: str, target: str) -> str:  # same binding: the target wins over a library file of the alias' name
        return (f'  <alias binding="same"><family>{escape(name)}</family><prefer><family>{escape(target)}</family>'
                "</prefer></alias>\n")  # fmt: skip

    apple_keywords = {*APPLE_SYSTEM_FAMILIES, *APPLE_DESIGN_FAMILIES}

    def family_alias(name: str, target: str) -> str:
        # <alias> ignores blanks, so a Mac alias for "YuGothic" would also answer "Yu Gothic".
        if name in apple_keywords:
            return alias(name, target)
        return (
            f'  <match target="pattern"><test name="family" ignore-blanks="false"><string>{escape(name)}</string>'
            f'</test><edit name="family" mode="prepend" binding="same"><string>{escape(target)}</string></edit>'
            "</match>\n"
        )

    # a face only under the set's names it has, as the device's own text stack; a hidden one not under its full name;
    # a Mac's Safari also under the localized and full names CoreText indexes
    mac = apple and env_platform(env) == "macos" and not env.get("mobile")
    localized = coretext_localized_rules() if mac else ""
    scan = fontconfig_scan(accept, hidden_targets(families, aliases, fallback), localized)
    conf = (
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n<fontconfig>\n'
        + "".join(f"  <dir>{escape(d)}</dir>\n" for d in dirs)
        + "".join(f"  <cachedir>{escape(str(c))}</cachedir>\n" for c in font_caches(tmp, scan))
        + scan
        + reject_files(reject)
        + fontconfig_hidden(families, aliases, fallback)
        + "".join(family_alias(a, t) for a, t in aliases.items())
        + "".join(alias(g, t) for g, t in generics.items())
        + fontconfig_select(accept, faces)
        + "</fontconfig>\n"
    )
    return families, conf


def sandbox_paths(procenv: dict[str, str], tmp: Path, font_dir: Path | None) -> list[tuple[str, bool]]:
    """(path, read_only) a Linux session adds to WebKitGTK's bubblewrap sandbox of its web process (runner.py), beyond
    what WebKit's launcher binds itself (system and library directories, the X display, the session's audio server,
    fonts' system directories, GStreamer's): the session's fontconfig file and cache, its font library, and the
    directories of its capture files and rings (LDS_CAPTURE_LIST: 0056's files, 0063/0064's rings, which LDS may
    create after the web process starts), and OpenSSL's trust store where SSL_CERT_FILE or SSL_CERT_DIR names one
    outside the system's: the ICE agent's TURN over TLS (0082) verifies the server with OpenSSL's defaults."""
    cache = tmp / "fontconfig"
    cache.mkdir(exist_ok=True)
    paths = [(str(tmp / "fonts.conf"), True), (str(cache), False)]
    for var in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        if (trust := procenv.get(var)) and Path(trust).exists():
            paths.append((str(Path(trust).resolve()), True))
    if font_dir and font_dir.is_dir():
        paths.append((str(font_dir.resolve()), True))
    try:
        listed = json.loads(base64.b64decode(procenv.get("LDS_CAPTURE_LIST") or "W10="))
    except ValueError:
        listed = []
    for item in listed if isinstance(listed, list) else []:
        for key in ("file", "live"):
            if isinstance(item, dict) and isinstance(item.get(key), str) and Path(item[key]).is_absolute():
                parent = Path(item[key]).resolve().parent
                if parent.is_dir() and (str(parent), True) not in paths:
                    paths.append((str(parent), True))
    return paths


def _audio_server(directory: Path, env: dict[str, Any]) -> subprocess.Popen[bytes]:
    """The session's own PulseAudio server (a null sink with the planned rate and channels, else stereo 48 kHz), so
    WebKitGTK's GStreamer audio never looks for a server of this host (without one its device monitor crashes the
    web process)."""
    from lds.media.audio import VirtualAudio

    pulseaudio = shutil.which("pulseaudio")
    if not pulseaudio:  # status() requires it; removed since it probed
        raise RuntimeError("pulseaudio is not installed (apt install pulseaudio)")
    audio = VirtualAudio(directory, {"output": env.get("audio_output") or {}})
    proc = subprocess.Popen(audio.argv(pulseaudio), env=audio.prepare(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    for _ in range(200):
        if audio.sock.exists() or proc.poll() is not None:
            break
        time.sleep(0.025)
    if not audio.sock.exists():
        _stop(proc)
        log = directory / "pulse.log"
        tail = log.read_text(errors="replace", encoding="utf-8")[-300:] if log.exists() else ""
        raise RuntimeError(f"the session's audio server did not start: {tail}")
    return proc


def _stop(proc: subprocess.Popen[bytes]) -> None:
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def run(
    env: dict[str, Any],
    url: str,
    *,
    action: str = "evaluate",
    script: str | None = None,
    standalone: bool | None = None,
    audio_session: bool = False,
    pointer: str | None = None,
    hover: bool | None = None,
    webgl: dict[str, Any] | None = None,
    font_dir: Path | None = None,
    build_features: Collection[str] = (),
    timeout_ms: int = 20000,
    settle_ms: int = 0,
    proxy: str | None = None,
    bypass: list[str] | None = None,
    trust: dict[str, str] | None = None,
    cgroup: Path | float | None = None,
    webrtc_relay: int | None = None,
    device: dict[str, Any] | None = None,
    cookie_profile: Path | None = None,
    permissions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One WebKit operation: load `url` with the profile `env` applied, then evaluate `script` (action "evaluate": an
    expression; "call_async": an async function body whose result is awaited) or take a screenshot.

    `standalone` / `audio_session` give the Apple-only navigator surface the device had, `pointer` / `hover` its
    pointer and hover media values (patch 0007 only; see `engine_env`); `device` its screen, window, viewport and
    Safari event surface (lds.devicelab.engines.webkit_device: patches 0011-0015, and the build features and stock
    preferences it needs, device_switches); `font_dir` is a font library added to the
    profile's font set (env["fonts"]); `build_features`: the prefix's build features (BUILD_SWITCHES) shown to pages,
    every other one is switched off; `cgroup` a CPU quota (lds.platform.cpu_quota): a cgroup the runner joins before
    WebKit starts, so its processes run in it, or on Windows the rate its job object caps them at. `proxy`: every
    request goes to the LDS TLS proxy at this URL (TlsProxy.url; WebKit gets its SOCKS5 face on the same port),
    except to the "host:port" entries of `bypass` (LDS's own loopback pages); `trust`: host -> the one PEM
    certificate WebKit allows for it (TlsProxy.leaf_pem), all other TLS errors stay fatal; the proxy's X-LDS-Next-Hop
    gives nextHopProtocol (patch 0010). `webrtc_relay`: the session's UDP relay port (lds.devicelab.tls.Route.udp):
    every ICE datagram goes there (patch 0009); the "webrtc" build feature needs it, so WebRTC never sends from this
    host's interfaces. `permissions`: the profile's permission states (name -> granted/denied/prompt), the page's
    navigator.permissions answers and requests (prompt: a request nobody answers, as an unanswered Safari prompt);
    env["geolocation"] is the position a granted request gets (the session's exit, lds.devicelab.sessions). Returns the
    runner's
    result dict ({"ok": True, "result": <json string>} or {"ok": True, "png_base64": ...}), or raises
    WebKitUnavailable / RuntimeError on a backend failure (a crashed web process too).
    `webgl`: the device's WebGL surface (lds.devicelab.engines.webkit_surface: patches 0017-0019; a runner given one
    refuses a library without its patch); env.webgl_caps applies where the library has patch 0018.
    """
    launch = _launch(env, url, action=action, script=script, standalone=standalone, audio_session=audio_session,
                     pointer=pointer, hover=hover, build_features=build_features, timeout_ms=timeout_ms,
                     settle_ms=settle_ms, proxy=proxy, bypass=bypass, trust=trust, cgroup=cgroup,
                     webrtc_relay=webrtc_relay, device=device, webgl=webgl, permissions=permissions,
                     cookie_profile=cookie_profile)  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="lds-webkit-") as tmp_name, _session(launch, Path(tmp_name), font_dir):
        try:
            # UTF-8 both ways (the runner's stderr has WebKit's and GStreamer's messages): not Windows' code page
            proc = subprocess.run(launch.argv, input=json.dumps(launch.req), capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=timeout_ms / 1000 + 30, env=launch.procenv)  # fmt: skip
        except subprocess.TimeoutExpired as e:
            raise RuntimeError("the WebKit runner did not answer in time") from e
        finally:
            if MAC and launch.req.get("cpu_rate"):  # a runner killed mid-cycle leaves its processes stopped
                from lds.runtime.webkit.runner_mac import resume, run_pids

                resume(run_pids(launch.procenv["LDS_RUN_MARK"]))
    line = next((ln for ln in reversed(proc.stdout.splitlines()) if ln.strip().startswith("{")), "")
    if not line:
        raise RuntimeError(f"the WebKit runner produced no result: {proc.stderr[-300:]}")
    out: dict[str, Any] = json.loads(line)
    _refused(out)
    if not out.get("ok"):
        raise RuntimeError(f"WebKit runner error: {out.get('error')}")
    return out


def _refused(out: dict[str, Any]) -> None:
    if out.get("missing"):  # the library this runner loaded is stock (replaced since status() probed it)
        _probe.cache_clear()
        raise WebKitUnavailable(f"{_stock(out['lib'], out['missing'])} (see native/webkit/README.md)")


class _Launch:
    """A runner's command line, request and process environment (before the session's own directories)."""

    def __init__(
        self,
        argv: list[str],
        req: dict[str, Any],
        procenv: dict[str, str],
        env: dict[str, Any],
        apple_fonts: bool = False,
    ) -> None:
        self.argv, self.req, self.procenv, self.env = argv, req, procenv, env
        self.apple_fonts = apple_fonts  # LDS_APPLE_CSS: Safari's system font names alias the device's system font


def _launch(
    env: dict[str, Any],
    url: str,
    *,
    action: str,
    script: str | None,
    standalone: bool | None,
    audio_session: bool,
    pointer: str | None,
    hover: bool | None,
    build_features: Collection[str],
    timeout_ms: int,
    settle_ms: int,
    proxy: str | None,
    bypass: list[str] | None,
    trust: dict[str, str] | None,
    cgroup: Path | float | None,
    webrtc_relay: int | None,
    device: dict[str, Any] | None,
    webgl: dict[str, Any] | None = None,
    trust_proxy: bool = False,
    permissions: dict[str, str] | None = None,
    cookie_profile: Path | None = None,
) -> _Launch:
    state, why = status()
    if state != "ok":
        raise WebKitUnavailable(f"{why} (see native/webkit/README.md)")
    check_zone(prefix(), env.get("timezone"))  # never a silent UTC
    device = device or {}
    have = features()
    needed, prefs = device_switches(device, have)
    if "eme_fairplay" not in have:  # Safari's key system needs 0034: without it, EME stays as the device row says
        needed.discard("encrypted_media")
    # a prefix without them (the Cocoa port's not_built): the device's rows say UNSUPPORTED (engines.applies)
    needed -= {"device_orientation", "orientation_events"} - have
    build_features = {*build_features, *needed}
    if unknown := sorted(set(build_features) - BUILD_SWITCHES.keys()):
        raise ValueError(f"no WebKit build features {', '.join(unknown)} (lds.runtime.webkit.BUILD_SWITCHES)")
    if lacking := sorted(set(build_features) - have):
        raise WebKitUnavailable(f"the LDS WebKitGTK prefix here lacks build features {', '.join(lacking)}")
    if "webrtc" in build_features and not webrtc_relay:
        raise ValueError("WebRTC needs the session's UDP relay (webrtc_relay): ICE would leave from this host")
    switches = {sw: name in build_features for name, sws in BUILD_SWITCHES.items() for sw in sws}
    params = engine_env(env, standalone=standalone, audio_session=audio_session, pointer=pointer, hover=hover,
                        touch="touch" in have, device=device, webgl=webgl, webgl_caps="webgl_caps" in have,
                        features=have)  # fmt: skip
    for feature, names in FEATURE_MARKERS.items():  # an optional patch's parameters only for a library with it
        if feature not in have:
            for name in names:
                params.pop(name, None)
    if "LDS_SAFARI_RTC" in params and "webrtc" in build_features:
        prefs = {**dict.fromkeys(WEBRTC_CODEC_PREFERENCES.values(), True), **prefs}
    if "LDS_WEBGL_IN_WORKERS" in params:  # 0017 with the stock switch, never one without the other
        prefs[WEBGL_IN_WORKERS] = True
    if "webgl_gpu_process" in have and params.get("LDS_WEBGL_SWIFTSHADER") == "1":  # 0072: WebGL off the page's process
        prefs[WEBGL_GPU_PROCESS] = True
    if params.get("LDS_SKIA_PORTABLE"):  # 0038: the canvas on Skia's CPU raster, never this host's GL
        prefs[CANVAS_GPU] = False
    # the optional patches this run uses: a library swapped since without one is refused
    optional = [m for ms in FEATURE_MARKERS.values() if params.keys() & set(ms) for m in ms]
    optional += [v for v in PATCH_FEATURES.values() if v in params and not v.startswith("JSC_")]  # libwebkit2gtk's own
    markers = [m for m in (*required_markers(), *optional) if m not in ABSENT]
    # the LDS TLS proxy serves SOCKS5 on its port too: WebKit gets that face, as libsoup offers HTTP/2 only off HTTP
    # proxies; the environment keeps its HTTP face for libproxy (DNS prefetch, below)
    socks = proxy.replace("http://", "socks5://", 1) if proxy and proxy.startswith("http://") else proxy
    window = dict(device.get("window") or {})
    if env.get("viewport"):  # the profile's viewport: the snapshot's inner size unless the profile overrides it
        window["inner"] = env["viewport"]
    req = {"env": env, "url": url, "action": action, "script": script, "timeout_ms": timeout_ms,
           "settle_ms": settle_ms, "proxy": socks, "bypass": bypass, "trust": trust, "markers": markers,
           "cgroup": str(cgroup) if isinstance(cgroup, Path) else None, "switches": {**switches, **prefs},
           "cpu_rate": cgroup if isinstance(cgroup, float) else None,  # Windows: lds.platform.cpu_quota's
           "window": window or None, "trust_proxy": bool(proxy and trust_proxy),
           "permissions": dict(permissions or {}),
           # 0039 names WebKit's mock capture devices (the stock enable-mock-capture-devices setting) as the device's
           "mock_capture": "LDS_CAPTURE_DEVICES" in params or "LDS_CAPTURE_LIST" in params,
           # a WKWebView app's window.webkit.messageHandlers (the stock API), with Chrome for iOS's scripts (0051)
           "message_handlers": list(CRIOS_HANDLERS) if "LDS_CRIOS_SCRIPTS" in params else []}  # fmt: skip
    # Device Lab sessions are private. Only a caller with an explicit persistent
    # profile may supply a cookie directory. Never take it from the page or capture.
    if cookie_profile is not None:
        if "LDS_PARTITIONED_COOKIES" not in params:
            raise WebKitUnavailable("the WebKit profile needs partitioned cookie support")
        cookie_profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        req["cookie_db"] = str(cookie_profile.resolve() / "cookies.sqlite")
    # drive the virtual display at the device's own resolution so screen.width/height match (not the xvfb default);
    # a retina device (device_scale_factor 2) runs at 2x physical pixels with GDK_SCALE so devicePixelRatio is 2 too.
    screen = env.get("screen") or {}
    w, h = int(screen.get("width") or 1280), int(screen.get("height") or 1024)
    dsf = env.get("device_scale_factor") or 1
    scale = int(dsf) if float(dsf) == int(dsf) and int(dsf) >= 1 else 1  # GDK scale is integer-only
    where = prefix()
    procenv = {**os.environ, **(runner_env(where) if where else {})}
    procenv.pop("LDS_PARTITIONED_COOKIES", None)
    procenv.pop("LDS_EXTERNAL_TEXTURE", None)
    for var in ("LDS_GPU_ARITHMETIC", "LDS_SAFARI_GPU", "LDS_SWIFTSHADER_FP16"):
        procenv.pop(var, None)
    for var in ("LDS_WEBRTC_UDP_RELAY", "LDS_NEXT_HOP_HEADER", "LDS_ICE_PORTS", "LDS_SAFARI_RTC", "LDS_WEBRTC_CODECS",
                "LDS_RTC_LAN_ADDRESS"):  # fmt: skip
        procenv.pop(var, None)
    if proxy:  # WebKit's DNS prefetch asks the default GProxyResolver (libproxy: these variables), not the WebContext:
        procenv = {k: v for k, v in procenv.items() if k.lower() not in ("http_proxy", "https_proxy", "no_proxy")}
        procenv["http_proxy"] = procenv["https_proxy"] = proxy  # "direct" there would resolve names on this host
        procenv["LDS_NEXT_HOP_HEADER"] = "1"  # patch 0010: nextHopProtocol is the proxy's hop to the origin
    if webrtc_relay:
        procenv["LDS_WEBRTC_UDP_RELAY"] = str(int(webrtc_relay))  # patch 0009
    if scale > 1:
        procenv["GDK_SCALE"] = str(scale)
    # fontconfig ranks a family's faces by the locale's language before their weight (FcDefaultSubstitute takes
    # LC_ALL/LANG, which runner.py sets to the profile's): under ru Futura, Didot and Avenir matched their Bold or Heavy
    # face, the only ones with Cyrillic, for a regular weight. CoreText takes a family's face by its traits
    # alone, and LDS Chromium runs under C.UTF-8: the default language is English, as there
    procenv["FC_LANG"] = "en"
    procenv.update(params)
    # Dawn's Vulkan CPU adapter, ANGLE's Vulkan for WebGL (0071): the loader opens the software driver only
    if "webgpu" in build_features or params.get("LDS_WEBGL_SWIFTSHADER") == "1":
        for var in (
            "VK_DRIVER_FILES",
            "VK_ICD_FILENAMES",
            "VK_ADD_DRIVER_FILES",
            "VK_INSTANCE_LAYERS",
            "VK_LOADER_LAYERS_ENABLE",
        ):  # never a driver or layer the service inherited
            procenv.pop(var, None)
        procenv.update(vulkan.software_driver(where))
    languages = [str(x) for x in env.get("languages") or [] if x]
    if (WINDOWS or MAC) and languages:  # curl's (win/0010) and CFNetwork's (mac/0019) header would be this host's form
        from lds.devicelab.engines import safari_accept_language

        procenv.setdefault("LDS_ACCEPT_LANGUAGE", safari_accept_language(languages))
    if WINDOWS:  # WebDriver opens MiniBrowser at the window's size; the screen is win/0007's LDS_SCREEN_SIZE
        procenv.pop("GDK_SCALE", None)
        if screen.get("width") and screen.get("height"):
            procenv["LDS_SCREEN_SIZE"] = f"{w},{h}"
        req["bin"] = str((where or Path()) / "bin")
        return _Launch([sys.executable, str(RUNNER_WIN)], req, procenv, env, apple_fonts="LDS_APPLE_CSS" in params)
    if MAC:  # the view and window are the runner's; the screen is mac/0011's LDS_SCREEN_SIZE, the zone the web's TZ
        procenv.pop("GDK_SCALE", None)
        procenv["LDS_SCREEN_SIZE"] = f"{w},{h}"
        if "audio_sample_rate" in have:  # mac/0014: never this Mac's output; without the device's, WebKitGTK's own
            procenv.setdefault("LDS_AUDIO_SAMPLE_RATE", "44100")
            procenv.setdefault("LDS_AUDIO_CHANNELS", "2")
        procenv["LDS_GAMEPADS"] = "none"  # mac/0023: the Gamepad API never lists this Mac's controllers
        procenv["LDS_RUN_MARK"] = os.urandom(16).hex()  # its XPC services' mark (runner_mac.cap_cpu's duty cycle)
        # mac/0028: WebAuthn answers the device's (LDS_WEBAUTHN); without them none at all, as GTK's, never this Mac's
        req["switches"]["WebAuthentication"] = "LDS_WEBAUTHN" in procenv
        if env.get("timezone"):
            procenv["TZ"] = str(env["timezone"])
        req["frameworks"] = str((where or Path()) / "Frameworks")
        return _Launch([sys.executable, str(RUNNER_MAC)], req, procenv, env, apple_fonts="LDS_APPLE_CSS" in params)
    argv = ["xvfb-run", "-a", "-s", f"-screen 0 {w * scale}x{h * scale}x24", SYS_PY, str(RUNNER)]
    return _Launch(argv, req, procenv, env, apple_fonts="LDS_APPLE_CSS" in params)


@contextlib.contextmanager
def _session(launch: _Launch, tmp: Path, font_dir: Path | None) -> Iterator[None]:
    """The run's own HOME and XDG directories, closed font set and audio server, in `tmp`, while it runs."""
    procenv = launch.procenv
    # the session's own HOME and XDG directories: no fontconfig, WebKit website data or audio server of the
    # service user reaches it (GStreamer keeps the user's plugin registry: a cache of installed plugins)
    user_cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    procenv.setdefault("GST_REGISTRY", str(user_cache / "gstreamer-1.0" / "registry.x86_64.bin"))
    home = tmp / "home"
    procenv["HOME"] = str(home)
    for name, sub in (("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                      ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):  # fmt: skip
        (home / sub).mkdir(parents=True, mode=0o700)
        procenv[name] = str(home / sub)
    if WINDOWS and not windows_fontconfig():  # a prefix without win/0021: the host's fonts, Safari's or Windows' own
        launch.req["settings"] = windows_font_settings(launch.env, windows_families())
    elif MAC:  # no fontconfig on Cocoa: the web process finds only the set's families by name (mac/0012)
        families = mac_session_families(launch.env)
        procenv["LDS_FONT_FAMILIES"] = _b64(families)
        procenv.update(mac_font_files(launch.env, font_dir))  # mac/0038: the identity's own files, registered
        if aliases := (launch.env.get("fonts") or {}).get("aliases"):  # mac/0038: "Kefa" answered with Kefa III
            procenv["LDS_FONT_ALIASES"] = _b64(aliases)
        launch.req["settings"] = font_settings(launch.env, families)
        mac_media_dir(procenv, tmp / "media")
    else:
        families, conf = session_fonts(launch.env, font_dir, tmp, apple=launch.apple_fonts)
        (tmp / "fonts.conf").write_text(conf, encoding="utf-8")
        procenv["FONTCONFIG_FILE"] = str(tmp / "fonts.conf")
        launch.req["settings"] = font_settings(launch.env, families)
        launch.req["sandbox"] = sandbox_paths(procenv, tmp, font_dir)
    # 0063: every audio output silent in the engine, no audio server (never this host's devices: Windows too); a
    # library without it: one of the session's own (PulseAudio, Linux)
    pulse = None if "audio_live" in features() or WINDOWS or MAC else _audio_server(tmp / "pulse", launch.env)
    if pulse is None:
        procenv["LDS_AUDIO_SINK"] = "null"
    else:
        procenv["PULSE_SERVER"] = f"unix:{tmp / 'pulse' / 'pa.sock'}"
    if MAC:  # WebKit's XPC services start without the runner's environment: libxpc gives them __XPC_<name> ones
        from lds.runtime.webkit.runner_mac import xpc_environment

        procenv.update(xpc_environment(procenv))
    try:
        yield
    finally:
        if pulse is not None:
            _stop(pulse)


FLICK_STEPS, FLICK_S = 10, 0.16  # a wheel's scroll on a touch device: the finger's moves and their time (Live)


class Live:
    """An interactive WebKit session: the runner's "serve" mode on its own virtual display, for a person
    (the live view: frames and input) and an agent (input, evaluate, screenshot), until close(). Messages are the
    runner's protocol (runner.py). `start` returns once the first page has loaded; frames go to every viewer
    (`frames`), and the runner sends them only while someone watches."""

    def __init__(self, launch: _Launch, font_dir: Path | None, desktop: Desktop | None = None) -> None:
        self._launch, self._font_dir, self._desktop = launch, font_dir, desktop
        self._stack = contextlib.ExitStack()
        self.proc: asyncio.subprocess.Process | None = None
        self.url = ""
        self.error = ""
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._viewers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._reader: asyncio.Task[None] | None = None
        self._started: asyncio.Future[dict[str, Any]] | None = None
        self.ended = asyncio.Event()
        points = launch.procenv.get("LDS_MAX_TOUCH_POINTS", "")  # a touch device: the engine's own test (0007, 0073)
        self._touch = points.isdigit() and 0 < int(points) <= 10
        self._finger = False  # the mouse's left button is down, as the finger on a touch device

    @classmethod
    async def start(
        cls,
        env: dict[str, Any],
        url: str,
        *,
        font_dir: Path | None = None,
        timeout_ms: int = 60000,
        visible: bool = False,
        desktop: Desktop | None = None,
        **kwargs: Any,
    ) -> Live:
        """`kwargs`: run()'s standalone, audio_session, pointer, hover, build_features, proxy, bypass, trust, cgroup,
        webrtc_relay, device, webgl and permissions, and `trust_proxy`: the session's TLS proxy verifies every
        origin itself, so WebKit takes the certificates it presents for any host (a person browses anywhere: see
        runner.py). `visible`: the window is a physical one on a desktop, this process' own or `desktop` (this user's
        desktop session: the runner starts there, lds.platform.desktop). Windows and macOS only: WebKitGTK's screen is
        its X screen, so the GTK runner keeps its own Xvfb at the device's size."""
        given = {"standalone": None, "audio_session": False, "pointer": None, "hover": None, "build_features": (),
                 "proxy": None, "bypass": None, "trust": None, "cgroup": None, "webrtc_relay": None,
                 "device": None, "webgl": None, "permissions": None, **kwargs}  # fmt: skip
        launch = _launch(env, url, action="serve", script=None, timeout_ms=timeout_ms, settle_ms=0, **given)
        launch.req["visible"] = visible = visible and (WINDOWS or MAC)
        live = cls(launch, font_dir, desktop if visible else None)
        try:
            await live._spawn(timeout_ms)
        except BaseException:
            await live.close()
            raise
        return live

    async def _spawn(self, timeout_ms: int) -> None:
        tmp = Path(self._stack.enter_context(tempfile.TemporaryDirectory(prefix="lds-webkit-live-")))
        self._stack.enter_context(_session(self._launch, tmp, self._font_dir))
        if self._desktop is not None:  # its stdin and stdout through the desktop session's relay
            self.proc = await open_pipes(self._desktop.session, self._launch.argv, self._launch.procenv)  # type: ignore[assignment]
        else:
            self.proc = await asyncio.create_subprocess_exec(
                *self._launch.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=self._launch.procenv, limit=64 * 1024 * 1024,
                start_new_session=True,
            )  # fmt: skip
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(self._launch.req).encode() + b"\n")
        await self.proc.stdin.drain()
        self._started = asyncio.get_running_loop().create_future()
        self._reader = asyncio.create_task(self._read())
        try:
            first = await asyncio.wait_for(asyncio.shield(self._started), timeout_ms / 1000 + 30)
        except TimeoutError as e:
            raise RuntimeError("the WebKit session did not start in time") from e
        _refused(first)
        if first.get("type") != "started":
            raise RuntimeError(f"WebKit runner error: {first.get('error') or first}")
        self.url = str(first.get("url") or "")

    async def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            while line := await self.proc.stdout.readline():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                kind = msg.get("type")
                # before the first load only the start (or the runner's one-shot error answer) comes
                if self._started is not None and not self._started.done() and kind in ("started", None, "exit"):
                    self._started.set_result(msg)
                    continue
                if kind == "url":
                    self.url = str(msg.get("url") or "")
                elif kind == "exit":
                    self.error = str(msg.get("error") or "")
                if kind in ("result", "screenshot") and (fut := self._waiting.pop(msg.get("id"), None)):
                    if not fut.done():
                        fut.set_result(msg)
                    continue
                for q in self._viewers:
                    if q.qsize() < 8:  # a slow viewer misses frames instead of growing a queue
                        q.put_nowait(msg)
        finally:
            await self.proc.wait()
            if self._started is not None and not self._started.done():
                self._started.set_result({"type": "exit", "error": "the WebKit runner exited before the page loaded"})
            for fut in self._waiting.values():
                if not fut.done():
                    fut.set_exception(RuntimeError(self.error or "the WebKit session ended"))
            self._waiting.clear()
            for q in self._viewers:
                q.put_nowait({"type": "exit", "error": self.error})
            self.ended.set()

    @property
    def display_mode(self) -> str:
        """Where its window is: this user's desktop session, this process' display, or none a person sees (Linux: the
        runner's own Xvfb; Windows and macOS: drawn offscreen)."""
        if self._desktop is not None:
            return "desktop"
        if self._launch.req.get("visible"):
            return "display"
        return "offscreen" if WINDOWS or MAC else "xvfb"

    async def set_timezone(self, zone: str) -> str | None:
        """a new exit's zone from the session's next navigation on (runner.py's "timezone": that page in a
        new web process with the new TZ); None, or why this port cannot.
        shortcut: Cocoa's XPC services take TZ when the runner starts and the Windows port the context's override;
        both need a native WebKit change (a web process message) to follow a new exit."""
        if WINDOWS or MAC:
            return "this WebKit port takes the time zone only when the session starts"
        await self.send({"type": "timezone", "timezone": zone})
        return None

    async def send(self, msg: dict[str, Any]) -> None:
        """One input message (mouse, wheel, key, touch, text, navigate, reload, screencast). On a touch device (the
        engine's LDS_MAX_TOUCH_POINTS above 0) the mouse's left button is its finger and a wheel's scroll a flick of
        it (finger_input), as Chromium's touch profiles take the mouse (lds.runtime.input.touch_profile): the page gets
        the device's touches, never a mouse or a wheel the device lacks."""
        for out, pause in self.finger_input(msg) if self._touch else [(msg, 0.0)]:
            if self.proc is None or self.proc.stdin is None or self.ended.is_set():
                raise RuntimeError("the WebKit session has ended")
            self.proc.stdin.write(json.dumps(out).encode() + b"\n")
            await self.proc.stdin.drain()
            if pause:
                await asyncio.sleep(pause)

    def finger_input(self, msg: dict[str, Any]) -> list[tuple[dict[str, Any], float]]:
        """A touch device's messages for `msg`, each with the pause after it: the left button's press, drag and release
        are a finger's touch (id 0), a hover or another button nothing (a finger has neither), a wheel's delta a flick
        (FLICK_STEPS moves over FLICK_S, the finger lifted moving: the page scrolls on with the device's momentum)."""
        kind, event = msg.get("type"), msg.get("event")
        if kind == "mouse":
            at = {k: msg[k] for k in ("x", "y", "modifiers") if k in msg}
            touch = {"mousePressed": "touchStart", "mouseMoved": "touchMove", "mouseReleased": "touchEnd"}.get(event)
            if msg.get("button", "left") != "left" or not touch or (touch != "touchStart" and not self._finger):
                return []
            self._finger = touch != "touchEnd"
            return [({"type": "touch", "event": touch, "id": 0, **at}, 0.0)]
        if kind == "wheel":
            x, y = float(msg.get("x") or 0), float(msg.get("y") or 0)
            dx, dy = float(msg.get("deltaX") or 0), float(msg.get("deltaY") or 0)
            path = [(x - dx * i / FLICK_STEPS, y - dy * i / FLICK_STEPS) for i in range(FLICK_STEPS + 1)]
            path.append(path[-1])  # lifted where the last move went, still moving
            events = ["touchStart"] + ["touchMove"] * FLICK_STEPS + ["touchEnd"]
            pause = FLICK_S / FLICK_STEPS
            return [({"type": "touch", "event": e, "id": 0, "x": px, "y": py}, pause if i < FLICK_STEPS else 0.0)
                    for i, (e, (px, py)) in enumerate(zip(events, path, strict=True))]  # fmt: skip
        return [(msg, 0.0)]

    async def request(self, msg: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
        """An evaluate or screenshot message and its answer."""
        n = next(self._ids)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[n] = fut
        try:
            await self.send({**msg, "id": n})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._waiting.pop(n, None)

    @contextlib.asynccontextmanager
    async def frames(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """A viewer's queue of the runner's messages (frames, url, exit) while it watches."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._viewers.add(q)
        try:
            await self.send({"type": "screencast", "on": True})
            yield q
        finally:
            self._viewers.discard(q)
            if not self._viewers and not self.ended.is_set():
                with contextlib.suppress(RuntimeError, ConnectionError):
                    await self.send({"type": "screencast", "on": False})

    async def close(self) -> None:
        """Ends the runner (its display and WebKit processes with it), the audio server and the session directory."""
        proc = self.proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(RuntimeError, ConnectionError):
                await self.send({"type": "close"})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), 10)
        if proc is not None:
            with contextlib.suppress(ProcessLookupError):
                if WINDOWS:  # runner_win's job object ends WebDriver, MiniBrowser and WebKit's processes with it
                    proc.kill()
                else:  # its own process group (start_new_session): whatever of xvfb-run, Xvfb and WebKit's
                    os.killpg(proc.pid, 9)  # processes is left, which holds its stdout open
            await proc.wait()
        if self._reader is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._reader), 5)
            except TimeoutError:  # a process outside the group still holds the pipe: stop reading it
                self._reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._reader
        self._stack.close()
