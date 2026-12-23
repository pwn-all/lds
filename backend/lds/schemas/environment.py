"""BrowserEnvironmentConfig: what the profile's browser environment should look like."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_LANG = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


class Strict(BaseModel):
    # no NaN/Infinity: stored JSON must stay standard JSON (a non-finite float breaks every later export)
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Size(Strict):
    width: int = Field(ge=200, le=16384)
    height: int = Field(ge=200, le=16384)


class ScreenArea(Strict):
    """A rectangle on the screen in CSS pixels; a display left of or above the primary one has negative coordinates."""

    x: int = Field(ge=-16384, le=16384)
    y: int = Field(ge=-16384, le=16384)
    width: int = Field(ge=1, le=16384)
    height: int = Field(ge=1, le=16384)


class ScreenDetail(Strict):
    """One screen of a device with several, as getScreenDetails() reports it (patch 0041's --lds-screens): its place
    and size, its available area, pixel ratio, colour depth, label and kind; `current` is the one the window is on
    (its size is the profile's screen)."""

    rect: ScreenArea
    avail: ScreenArea
    device_scale_factor: float = Field(default=1, ge=0.5, le=5)
    color_depth: Literal[24, 30] = 24
    label: str = Field(default="", max_length=128)
    internal: bool = False
    primary: bool = False
    current: bool = False


# The CSS system font keywords (font: menu ...), patch 0033's --lds-system-fonts
SYSTEM_FONT_KEYWORDS = ("caption", "icon", "menu", "message-box", "small-caption", "status-bar")


class SystemFont(Strict):
    """A CSS system font keyword's family and size in CSS px, as getComputedStyle reports them."""

    family: str = Field(min_length=1, max_length=64)
    size: float = Field(ge=1, le=96)

    @field_validator("family")
    @classmethod
    def _family(cls, v: str) -> str:
        if any(c in ",:" or ord(c) < 0x20 for c in v):  # patch 0033's list separators
            raise ValueError("a system font family has no comma, colon or control character")
        return v


class TouchInput(Strict):
    """A phone's touches made from the mouse (patch 0042): a fingertip's radius (CSS px: Touch.radiusX/Y, the pointer's
    width/height halved) and force (Touch.force, PointerEvent.pressure), and where the page's view starts on the
    device's screen (event screenX - clientX, screenY - clientY: below its status bar and toolbar)."""

    radius: float = Field(gt=0, le=100)
    force: float = Field(gt=0, le=1)
    offset_x: int = Field(default=0, ge=-16384, le=16384)
    offset_y: int = Field(default=0, ge=-16384, le=16384)


SensorType = Literal["accelerometer", "gyroscope", "magnetometer"]
# the permission names with a Chromium content setting (lds.runtime.browser.emulation.CONTENT_SETTINGS)
BlockablePermission = Literal[
    "geolocation",
    "notifications",
    "camera",
    "microphone",
    "clipboard-read",
    "midi",
    "background-sync",
    "persistent-storage",
    "accelerometer",
    "gyroscope",
    "magnetometer",
    "idle-detection",
    "local-fonts",
    "window-management",
    "storage-access",
    "payment-handler",
]


class SensorSet(Strict):
    """The device's motion sensors (patch 0044, --lds-sensors): none (a desktop: [] ) or a phone lying at
    rest in a pose (W3C DeviceOrientation degrees: beta front-back tilt, gamma left-right tilt, alpha the direction its
    top points to, counter-clockwise from north). Its readings are synthetic: gravity, a magnetic field, a slow drift
    and sensor noise, never this machine's sensors."""

    types: list[SensorType] = Field(default_factory=list, max_length=3)
    beta: float = Field(default=0, ge=-180, lt=180)
    gamma: float = Field(default=0, ge=-90, lt=90)
    alpha: float = Field(default=0, ge=0, lt=360)

    @model_validator(mode="after")
    def _types(self) -> SensorSet:
        if len(set(self.types)) != len(self.types) or (self.types and "accelerometer" not in self.types):
            raise ValueError("sensor types are distinct and a phone's include the accelerometer")
        return self


class BatteryStatus(Strict):
    """The device's battery (patch 0045, --lds-battery) when the browser starts: its level, whether it
    charges, how much of a full charge it gains or loses per hour (0: the level stays) and whether chargingTime and
    dischargingTime are estimates (a laptop, many phones) or Infinity until it is full (Chrome on Android without the
    battery's current)."""

    level: float = Field(ge=0.01, le=1)
    charging: bool
    rate: float = Field(default=0, ge=0, le=2)
    times: bool = True


class Connection(Strict):
    """navigator.connection.type and downlinkMax of the device (patch 0045, --lds-connection), which
    Chrome exposes on Android; downlink_max in Mbit/s, None: Infinity (Chrome on Android on Wi-Fi)."""

    type: Literal["wifi", "cellular", "ethernet", "bluetooth", "unknown"]
    downlink_max: float | None = Field(default=None, ge=0, le=1000000)


class SpeechVoice(Strict):
    """One of speechSynthesis.getVoices() (patch 0047): voiceURI is the name; local: localService."""

    name: str = Field(min_length=1, max_length=256)
    lang: str = Field(default="", max_length=35, pattern=r"^[ -~]*$")
    local: bool = True


class WebAuthnAnswers(Strict):
    """What WebAuthn answers about the device without a person (patch 0048, --lds-webauthn):
    isUserVerifyingPlatformAuthenticatorAvailable, isConditionalMediationAvailable, a Bluetooth LE radio for hybrid
    sign-in and, when captured, exactly its getClientCapabilities() (the extension:* entries are Blink's own)."""

    uvpaa: bool
    conditional: bool = True
    hybrid: bool = True
    capabilities: dict[str, bool] | None = Field(default=None, max_length=32)

    @field_validator("capabilities")
    @classmethod
    def _names(cls, v: dict[str, bool] | None) -> dict[str, bool] | None:
        if v is not None and any(not re.fullmatch(r"[!-~]{1,64}", k) or k.startswith("extension:") for k in v):
            raise ValueError("capability names are 1..64 printable characters, without the extension: entries")
        return v


class DisplayColor(Strict):
    """The device's display for CSS (patch 0049, --lds-display-color): its gamut (color-gamut) and whether
    it shows HDR (dynamic-range high; video-dynamic-range is experimental in Chromium 157 and never matches)."""

    gamut: Literal["srgb", "p3", "rec2020"]
    hdr: bool


class MediaCap(Strict):
    """What MediaCapabilities.decodingInfo() answers on the device for a video codec it decodes (patch
    0049, --lds-media-caps), and whether it has a hardware decoder for it (WebCodecs prefer-hardware)."""

    smooth: bool = True
    power_efficient: bool
    hardware: bool


BarcodeFormat = Literal[
    "aztec", "code_128", "code_39", "code_93", "codabar", "data_matrix", "ean_13", "ean_8", "itf", "pdf417", "qr_code",
    "unknown", "upc_a", "upc_e",
]  # fmt: skip
CODEC = re.compile(r"^[a-z0-9_-]{1,16}$")  # media::GetCodecName's spelling (h264, hevc, av1, aac, ac3, ...)
SYSTEM_COLOR = re.compile(r"^[a-z-]{1,40}$")  # Blink's lowercase CSS value names (canvas, highlight, accentcolor)


class Brand(Strict):
    brand: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=32)


class ClientHints(Strict):
    """User-Agent Client Hints metadata. `{major}`/`{full}` expand to the running build's version.

    A brand list left out (None) is the running build's own: Chromium and its GREASE entry in the order the build
    gives its major (patch 0001, feature ch_build_grease). An empty list sends no brands (navigator.userAgentData of
    a non-Chromium identity)."""

    brands: list[Brand] | None = None
    full_version_list: list[Brand] | None = None
    # the device browser's own brand ("Google Chrome"): a brand list left to the build is then the one that browser of
    # the build's version sends, its brand with Chromium and the GREASE entry in the build's order (patch 0060)
    brand: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9 ._-]+$")
    # the full version of the lists left to the build and uaFullVersion: a release of the build's major Google shipped
    # (patch 0060, feature ch_full_version; the build refuses another major). None: the most served one of the
    # platform (resolve_for_build), else the build's own
    full_version: str | None = Field(default=None, pattern=r"^\d{1,4}\.\d{1,4}\.\d{1,6}\.\d{1,6}$")
    platform: str = ""
    platform_version: str = ""
    architecture: str = ""
    bitness: str = ""
    model: str = ""
    mobile: bool = False
    wow64: bool = False


class Geolocation(Strict):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy: float = Field(default=50, gt=0, le=100000)


# WebGL limits LDS patch 0020 sets in ANGLE for a WebGL context (Context::initCaps; 0005 before it: the size limits
# only), with the OpenGL ES 2.0 (WebGL1) and ES 3.0 (WebGL2) minimum each may be lowered to (ES 2.0 tables 6.18-6.20,
# ES 3.0 tables 6.27-6.35; None: WebGL1 has no such limit). WebGL1's sizes are raised to what Chromium's GPU process
# requires of any context (context_group.cc: textures 2048, cube maps 256, renderbuffers 512), so no browser on real
# hardware reports less. MIN_PROGRAM_TEXEL_OFFSET is negative: at most -8, lowered towards it. Draw buffers in WebGL1
# come from WEBGL_draw_buffers, which requires 4.
WEBGL_LIMITS: dict[str, tuple[int | None, int]] = {
    "MAX_TEXTURE_SIZE": (2048, 2048),
    "MAX_CUBE_MAP_TEXTURE_SIZE": (256, 2048),
    "MAX_RENDERBUFFER_SIZE": (512, 2048),
    "MAX_VIEWPORT_DIMS": (1, 2048),
    "MAX_3D_TEXTURE_SIZE": (None, 256),
    "MAX_ARRAY_TEXTURE_LAYERS": (None, 256),
    "MAX_VERTEX_ATTRIBS": (8, 16),
    "MAX_VERTEX_UNIFORM_VECTORS": (128, 256),
    "MAX_FRAGMENT_UNIFORM_VECTORS": (16, 224),
    "MAX_VARYING_VECTORS": (8, 15),
    "MAX_COMBINED_TEXTURE_IMAGE_UNITS": (8, 32),
    "MAX_VERTEX_TEXTURE_IMAGE_UNITS": (0, 16),
    "MAX_TEXTURE_IMAGE_UNITS": (8, 16),
    "MAX_DRAW_BUFFERS": (4, 4),
    "MAX_COLOR_ATTACHMENTS": (4, 4),
    "MAX_SAMPLES": (None, 4),
    "MAX_ELEMENT_INDEX": (None, 2**24 - 1),
    "MAX_ELEMENTS_VERTICES": (None, 1),
    "MAX_ELEMENTS_INDICES": (None, 1),
    "MAX_UNIFORM_BUFFER_BINDINGS": (None, 24),
    "MAX_UNIFORM_BLOCK_SIZE": (None, 16384),
    "MAX_VERTEX_UNIFORM_COMPONENTS": (None, 1024),
    "MAX_FRAGMENT_UNIFORM_COMPONENTS": (None, 896),
    "MAX_VERTEX_UNIFORM_BLOCKS": (None, 12),
    "MAX_FRAGMENT_UNIFORM_BLOCKS": (None, 12),
    "MAX_COMBINED_UNIFORM_BLOCKS": (None, 24),
    "MAX_VERTEX_OUTPUT_COMPONENTS": (None, 64),
    "MAX_FRAGMENT_INPUT_COMPONENTS": (None, 60),
    "MAX_VARYING_COMPONENTS": (None, 60),
    "MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS": (None, 1024 + 12 * 16384 // 4),
    "MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS": (None, 896 + 12 * 16384 // 4),
    "MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS": (None, 64),
    "MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS": (None, 4),
    "MAX_TRANSFORM_FEEDBACK_SEPARATE_COMPONENTS": (None, 4),
    "MAX_PROGRAM_TEXEL_OFFSET": (None, 7),
    "MIN_PROGRAM_TEXEL_OFFSET": (None, -8),
}
# The values extensions and the core add (the capture's webgl.extension_parameters, keyed "<context>.<extension or
# core>.<NAME>"; a range by its maximum), lowered by patch 0020 with webgl_caps_ext_params: each spec's minimum (a
# cull distance count may be 0, and then the combined one too: ANGLE on Metal, Chrome on a Mac). They are limits of
# WebGLCaps too.
EXT_PARAM_MINIMUMS: dict[str, tuple[int | None, int]] = {
    "ALIASED_POINT_SIZE_RANGE": (1, 1),
    "ALIASED_LINE_WIDTH_RANGE": (1, 1),
    "MAX_TEXTURE_MAX_ANISOTROPY_EXT": (2, 2),
    "MAX_TEXTURE_LOD_BIAS": (2, 2),
    "SUBPIXEL_BITS": (4, 4),
    "MAX_VIEWS_OVR": (None, 2),
    "MAX_CLIP_DISTANCES_WEBGL": (None, 8),
    "MAX_CULL_DISTANCES_WEBGL": (None, 0),
    "MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL": (None, 0),  # 8 with cull distances (NO_CULL_COMBINED)
    # reported only (REPORTED_LIMITS, patch 0020 with webgl_caps_pls_reported): ANGLE binds the planes it enforces
    "MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL": (None, 4),
}
NO_CULL_COMBINED = 8  # below it only without cull distances (MAX_CULL_DISTANCES_WEBGL 0)
EXT_PARAM_LIMITS = frozenset(EXT_PARAM_MINIMUMS)
WEBGL_LIMITS |= EXT_PARAM_MINIMUMS


def ext_param_limits(params: dict[str, Any] | None) -> dict[str, int]:
    """The EXT_PARAM_LIMITS of a capture's webgl.extension_parameters: a range's maximum, the lower of the two
    contexts; a fractional value (a phone's line width 4095.9375) or one below the spec's minimum (a combined clip and
    cull count under 8 with cull distances) is none: the switch takes integers ANGLE can apply."""
    out: dict[str, int] = {}
    for key, value in (params or {}).items():
        name = str(key).rsplit(".", 1)[-1]
        v = max(value) if isinstance(value, list) and value else value
        number = isinstance(v, int | float) and not isinstance(v, bool) and v == int(v)
        if name in EXT_PARAM_LIMITS and number and int(v) >= EXT_PARAM_MINIMUMS[name][1]:
            out[name] = min(int(v), out.get(name, int(v)))
    combined = "MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL"
    if out.get(combined, NO_CULL_COMBINED) < NO_CULL_COMBINED and out.get("MAX_CULL_DISTANCES_WEBGL") != 0:
        del out[combined]
    return out


# Reported only (ANGLE enforces the per-stage limits; MAX_ELEMENTS_* are hints; pixel local storage keeps the host's
# planes and draw buffers): patch 0020 sets the device's value, also above the host's.
REPORTED_LIMITS = frozenset(
    {
        "MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS",
        "MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS",
        "MAX_ELEMENTS_VERTICES",
        "MAX_ELEMENTS_INDICES",
        "MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL",
    }
)
PLS_REPORTED = "MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL"  # a build with webgl_caps_pls_reported
# The size limits patch 0005 lowers on a build without 0020 (feature webgl_caps_angle).
SIZE_LIMITS = (
    "MAX_TEXTURE_SIZE",
    "MAX_CUBE_MAP_TEXTURE_SIZE",
    "MAX_RENDERBUFFER_SIZE",
    "MAX_VIEWPORT_DIMS",
    "MAX_3D_TEXTURE_SIZE",
    "MAX_ARRAY_TEXTURE_LAYERS",
)
# getShaderPrecisionFormat minimums [rangeMin, rangeMax, precision] (GLSL ES 1.00 and 3.00, section 4.5.2), as patch
# 0020 checks them; the keys are the capture's ("VERTEX_SHADER.MEDIUM_FLOAT", ...).
WEBGL_PRECISION: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "HIGH_FLOAT": ((62, 62, 16), (126, 126, 23)),
    "MEDIUM_FLOAT": ((14, 14, 10), (14, 14, 10)),
    "LOW_FLOAT": ((1, 1, 8), (1, 1, 8)),
    "HIGH_INT": ((16, 16, 0), (31, 30, 0)),
    "MEDIUM_INT": ((10, 10, 0), (15, 14, 0)),
    "LOW_INT": ((8, 8, 0), (8, 7, 0)),
}
# Renderbuffer formats the capture asks getInternalformatParameter(RENDERBUFFER, f, SAMPLES) about, by GL enum: the
# switch carries the enums, ANGLE has no name table in a release build.
SAMPLE_FORMATS: dict[str, int] = {
    "R8": 0x8229,
    "RG8": 0x822B,
    "RGBA8": 0x8058,
    "SRGB8_ALPHA8": 0x8C43,
    "RGB565": 0x8D62,
    "RGBA4": 0x8056,
    "RGB5_A1": 0x8057,
    "RGB10_A2": 0x8059,
    "DEPTH_COMPONENT16": 0x81A5,
    "DEPTH_COMPONENT24": 0x81A6,
    "DEPTH_COMPONENT32F": 0x8CAC,
    "DEPTH24_STENCIL8": 0x88F0,
    "DEPTH32F_STENCIL8": 0x8CAD,
    "STENCIL_INDEX8": 0x8D48,
    "R16F": 0x822D,
    "RG16F": 0x822F,
    "RGBA16F": 0x881A,
    "R32F": 0x822E,
    "RG32F": 0x8230,
    "RGBA32F": 0x8814,
    "R11F_G11F_B10F": 0x8C3A,
}
# The other limits LDS WebKit patch 0018 lowers, in ANGLE's caps of a WebGL context: getParameter reports them, ANGLE
# enforces them and the shader compiler's built-ins follow them, so shader-visible ones too. GL name -> the lowest and
# highest value a clamp takes (the GL ES minimum, ES 3.0's for WebGL2's own; MIN_PROGRAM_TEXEL_OFFSET narrows towards
# 0, at most ES's -8; MAX_ELEMENTS_* are hints, reported as given).
WEBGL_CLAMPABLE_LIMITS: dict[str, tuple[int, int]] = {
    "MAX_TEXTURE_SIZE": (64, 2048),
    "MAX_CUBE_MAP_TEXTURE_SIZE": (16, 2048),
    "MAX_RENDERBUFFER_SIZE": (1, 2048),
    "MAX_VIEWPORT_DIMS": (1, 2048),
    "MAX_3D_TEXTURE_SIZE": (256, 256),  # WebGL2 only; the patch ignores lower values
    "MAX_ARRAY_TEXTURE_LAYERS": (256, 256),
}
# The other limits LDS WebKit patch 0018 lowers, in ANGLE's caps of a WebGL context: getParameter reports them, ANGLE
# enforces them and the shader compiler's built-ins follow them, so shader-visible ones too. GL name -> the lowest and
# highest value a clamp takes (the GL ES minimum, ES 3.0's for WebGL2's own; MIN_PROGRAM_TEXEL_OFFSET narrows towards
# 0, at most ES's -8; MAX_ELEMENTS_* are hints, reported as given).
WEBKIT_CLAMPABLE_LIMITS: dict[str, tuple[int, int]] = {
    "MAX_VERTEX_ATTRIBS": (8, 1024),
    "MAX_VERTEX_UNIFORM_VECTORS": (128, 1 << 20),
    "MAX_FRAGMENT_UNIFORM_VECTORS": (16, 1 << 20),
    "MAX_VARYING_VECTORS": (8, 1024),
    "MAX_COMBINED_TEXTURE_IMAGE_UNITS": (8, 1024),
    "MAX_TEXTURE_IMAGE_UNITS": (8, 1024),
    "MAX_VERTEX_TEXTURE_IMAGE_UNITS": (0, 1024),
    "MAX_DRAW_BUFFERS": (1, 64),
    "MAX_COLOR_ATTACHMENTS": (1, 64),
    "MAX_SAMPLES": (4, 64),
    "MAX_ELEMENT_INDEX": ((1 << 24) - 1, (1 << 32) - 1),
    "MAX_ELEMENTS_VERTICES": (0, (1 << 31) - 1),
    "MAX_ELEMENTS_INDICES": (0, (1 << 31) - 1),
    "MAX_UNIFORM_BUFFER_BINDINGS": (24, 1024),
    "MAX_UNIFORM_BLOCK_SIZE": (16384, 1 << 31),
    "MAX_VERTEX_UNIFORM_COMPONENTS": (1024, 1 << 22),
    "MAX_FRAGMENT_UNIFORM_COMPONENTS": (896, 1 << 22),
    "MAX_VERTEX_UNIFORM_BLOCKS": (12, 1024),
    "MAX_FRAGMENT_UNIFORM_BLOCKS": (12, 1024),
    "MAX_COMBINED_UNIFORM_BLOCKS": (24, 1024),
    "MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS": (1024, 1 << 31),
    "MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS": (896, 1 << 31),
    "MAX_VERTEX_OUTPUT_COMPONENTS": (64, 1024),
    "MAX_FRAGMENT_INPUT_COMPONENTS": (60, 1024),
    "MAX_VARYING_COMPONENTS": (60, 4096),
    "MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS": (64, 4096),
    "MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS": (4, 64),
    "MAX_TRANSFORM_FEEDBACK_SEPARATE_COMPONENTS": (4, 64),
    "MAX_PROGRAM_TEXEL_OFFSET": (7, 1024),
    "MIN_PROGRAM_TEXEL_OFFSET": (-1024, -8),
}
_EXT = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_FONT_FAMILY = re.compile(r'^[^<>&"\\\x00-\x1f\x7f]{1,128}$')


class WebGLCaps(Strict):
    """WebGL capabilities of the profile's device (LDS patches 0005 and 0020, one switch --lds-webgl-caps): Blink makes
    the extensions outside the allow-lists unavailable; ANGLE lowers the limits, the shader precision formats and the
    renderbuffer formats' sample counts of every WebGL context, which the shader compiler and validation then
    enforce. It restricts (REPORTED_LIMITS aside); it never adds a capability or changes GPU strings."""

    webgl2: bool = True
    ext1: list[str] | None = Field(default=None, max_length=256)  # WebGL1 allow-list (None: no filtering)
    ext2: list[str] | None = Field(default=None, max_length=256)  # WebGL2 allow-list
    limits: dict[str, int] = Field(default_factory=dict)
    # getShaderPrecisionFormat: "VERTEX_SHADER.MEDIUM_FLOAT" -> [rangeMin, rangeMax, precision]
    precision: dict[str, list[int]] = Field(default_factory=dict)
    # WebGL2 getInternalformatParameter(RENDERBUFFER, format, SAMPLES): SAMPLE_FORMATS name -> sample counts
    samples: dict[str, list[int]] = Field(default_factory=dict)
    webkit_limits: dict[str, int] = Field(default_factory=dict)  # WEBKIT_CLAMPABLE_LIMITS: a WebKit session's only

    @field_validator("ext1", "ext2")
    @classmethod
    def _names(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and any(not _EXT.match(x) for x in v):
            raise ValueError("WebGL extension names are letters, digits and _")
        return v

    @model_validator(mode="after")
    def _limits(self) -> WebGLCaps:
        gl = f"WebGL{2 if self.webgl2 else 1}"
        for name, value in self.webkit_limits.items():
            if name not in WEBKIT_CLAMPABLE_LIMITS:
                raise ValueError(f"{name} is not a WebKit limit (allowed: {', '.join(WEBKIT_CLAMPABLE_LIMITS)})")
            low, high = WEBKIT_CLAMPABLE_LIMITS[name]
            if not low <= value <= high:
                raise ValueError(f"{name}={value} is outside what WebGL allows ({low}..{high})")
        for name, value in self.limits.items():
            if name not in WEBGL_LIMITS:
                raise ValueError(f"{name} is not a WebGL limit LDS sets (allowed: {', '.join(WEBGL_LIMITS)})")
            es2, es3 = WEBGL_LIMITS[name]
            floor = es3 if self.webgl2 or es2 is None else es2
            if name == "MIN_PROGRAM_TEXEL_OFFSET" and not -64 <= value <= floor:
                raise ValueError(f"{name}={value} is above the {gl} maximum {floor}")
            if name != "MIN_PROGRAM_TEXEL_OFFSET" and not floor <= value <= 2**32:
                raise ValueError(f"{name}={value} is below the {gl} minimum {floor}")
        combined = self.limits.get("MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL", NO_CULL_COMBINED)
        if combined < NO_CULL_COMBINED and self.limits.get("MAX_CULL_DISTANCES_WEBGL") != 0:
            raise ValueError(f"MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL={combined} needs MAX_CULL_DISTANCES_WEBGL 0")
        for key, ranges in self.precision.items():
            shader, _, kind = key.partition(".")
            if shader not in ("VERTEX_SHADER", "FRAGMENT_SHADER") or kind not in WEBGL_PRECISION:
                raise ValueError(f"{key} is not a shader precision format (VERTEX_SHADER.MEDIUM_FLOAT, ...)")
            least = WEBGL_PRECISION[kind][self.webgl2]
            if len(ranges) != 3 or any(not f <= v <= 127 for v, f in zip(ranges, least, strict=False)):
                raise ValueError(f"{key}={ranges} is below the {gl} minimum {list(least)}")
        for fmt, counts in self.samples.items():
            if fmt not in SAMPLE_FORMATS or any(c < 1 or c > 64 or c & (c - 1) for c in counts):
                raise ValueError(f"samples {fmt}={counts}: a renderbuffer format and powers of two")
        return self


# WebGPU limits patch 0028 lowers in Dawn (third_party/dawn/src/dawn/native/Limits.cpp), each with its class and
# WebGPU's default for a core adapter (the spec's, Dawn's "base" tier): a maximum goes no lower, an alignment no higher
# and stays a power of two. Chromium 157 reports exactly these in GPUAdapter.limits.
WEBGPU_LIMITS: dict[str, tuple[Literal["max", "align"], int]] = {
    "maxTextureDimension1D": ("max", 8192),
    "maxTextureDimension2D": ("max", 8192),
    "maxTextureDimension3D": ("max", 2048),
    "maxTextureArrayLayers": ("max", 256),
    "maxBindGroups": ("max", 4),
    "maxBindGroupsPlusVertexBuffers": ("max", 24),
    "maxBindingsPerBindGroup": ("max", 1000),
    "maxDynamicUniformBuffersPerPipelineLayout": ("max", 8),
    "maxDynamicStorageBuffersPerPipelineLayout": ("max", 4),
    "maxSampledTexturesPerShaderStage": ("max", 16),
    "maxSamplersPerShaderStage": ("max", 16),
    "maxStorageBuffersPerShaderStage": ("max", 8),
    "maxStorageBuffersInVertexStage": ("max", 8),
    "maxStorageBuffersInFragmentStage": ("max", 8),
    "maxStorageTexturesPerShaderStage": ("max", 4),
    "maxStorageTexturesInVertexStage": ("max", 4),
    "maxStorageTexturesInFragmentStage": ("max", 4),
    "maxUniformBuffersPerShaderStage": ("max", 12),
    "maxUniformBufferBindingSize": ("max", 65536),
    "maxStorageBufferBindingSize": ("max", 134217728),
    "minUniformBufferOffsetAlignment": ("align", 256),
    "minStorageBufferOffsetAlignment": ("align", 256),
    "maxVertexBuffers": ("max", 8),
    "maxBufferSize": ("max", 268435456),
    "maxVertexAttributes": ("max", 16),
    "maxVertexBufferArrayStride": ("max", 2048),
    "maxInterStageShaderVariables": ("max", 16),
    "maxColorAttachments": ("max", 8),
    "maxColorAttachmentBytesPerSample": ("max", 32),
    "maxComputeWorkgroupStorageSize": ("max", 16384),
    "maxComputeInvocationsPerWorkgroup": ("max", 256),
    "maxComputeWorkgroupSizeX": ("max", 256),
    "maxComputeWorkgroupSizeY": ("max", 256),
    "maxComputeWorkgroupSizeZ": ("max", 64),
    "maxComputeWorkgroupsPerDimension": ("max", 65535),
    "maxImmediateSize": ("max", 64),
}
_WEBGPU_FEATURE = re.compile(r"^[a-z0-9-]{1,64}$")


class WebGPUCaps(Strict):
    """WebGPU capabilities of the profile's device (LDS patch 0028, --lds-webgpu-caps): the GPU process exposes only the
    adapter features of the allow-list (requestDevice refuses the others), Dawn lowers the adapter's limits (reported
    and enforced: requestDevice refuses more), Blink answers getPreferredCanvasFormat(). It restricts; it never adds a
    feature or raises a limit. GPUAdapterInfo strings come from webgl_identity."""

    features: list[str] | None = Field(default=None, max_length=128)  # allow-list (None: no filtering)
    limits: dict[str, int] = Field(default_factory=dict)
    # SwiftShader execution setting, separate from the Dawn allow-list.
    subgroup_sizes: tuple[int, int] | None = None

    @field_validator("subgroup_sizes")
    @classmethod
    def _sizes(cls, v: tuple[int, int] | None) -> tuple[int, int] | None:
        if v and (v[0] > v[1] or any(n not in (4, 8, 16, 32, 64, 128) for n in v)):
            raise ValueError("subgroup sizes must be ordered powers of two from 4 to 128")
        return v

    # navigator.gpu.getPreferredCanvasFormat(); None: the build's own (rgba8unorm on Linux and Android)
    canvas_format: Literal["bgra8unorm", "rgba8unorm"] | None = None

    @field_validator("features")
    @classmethod
    def _names(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and any(not _WEBGPU_FEATURE.match(x) for x in v):
            raise ValueError("WebGPU feature names are lowercase letters, digits and -")
        return v

    @field_validator("limits")
    @classmethod
    def _limits(cls, v: dict[str, int]) -> dict[str, int]:
        for name, value in v.items():
            if name not in WEBGPU_LIMITS:
                raise ValueError(f"{name} is not a WebGPU limit LDS sets (allowed: {', '.join(WEBGPU_LIMITS)})")
            kind, default = WEBGPU_LIMITS[name]
            if kind == "max" and not default <= value < 2**63:
                raise ValueError(f"{name}={value} is below WebGPU's default {default}")
            if kind == "align" and (not 1 <= value <= default or value & (value - 1)):
                raise ValueError(f"{name}={value}: a power of two at most WebGPU's default {default}")
        return v


class WebGLRender(Strict):
    """How SwiftShader draws as a GPU, every field None for LDS's choice (emulation.webgl_render)."""

    # RGB565, RGBA4 and RGB5_A1 targets dithered as ANGLE does on Android (stock emulateDithering); None: on for a
    # profile that shows Android
    dither: bool | None = None
    # linear filtering weights rounded to this many bits (patch 0027), a GPU's sub-texel precision; 0: SwiftShader's
    # own fp32 weights; None: 8, as every GPU LDS knows (Vulkan subTexelPrecisionBits)
    filter_bits: int | None = Field(default=None, ge=0, le=16)
    filter_floor: bool = False  # the weights truncated instead of rounded to nearest
    # transcendental functions with a GPU's few-ulp errors (patch 0027) instead of SwiftShader's coarse sin, cos and
    # acos (2^-12.6, 2^-14); None: on
    math: bool | None = None
    # with math, sin, cos and tan to about 2^-24, large inputs too, as Apple's GPUs (patch 0027 math_precise)
    math_precise: bool = False
    # tan with a 12-bit reciprocal of cos, as a Mali's (patch 0027 tan_rcp12: 2^-12 where GPUs have about 2^-20)
    tan_rcp: bool = False
    # The device stores these packed render targets as RGBA8 when its GPU lacks native support.
    packed_rgba8: dict[Literal["RGB565", "RGBA4", "RGB5_A1"], bool] = Field(default_factory=dict)
    # WebGL2 uniform buffer range offsets on SwiftShader. WebGPU has its own limit.
    uniform_alignment: Literal[16, 32, 64, 128, 256] | None = None


class FontFace(Strict):
    """One face of a device's font file (its Local Font Access entry) that the font library holds byte for byte."""

    family: str
    postscript_name: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("family", "postscript_name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _FONT_FAMILY.match(v) or v != v.strip():
            raise ValueError('font names: 1-128 printable characters without < > & " \\')
        return v


class FontSet(Strict):
    """Font families the profile's browser can use (Linux: a per-profile fontconfig allow-list)."""

    families: list[str] = Field(min_length=1, max_length=2000)
    # alias family -> an installed family it renders as, like the device's own fontconfig (e.g. Android resolves
    # "Arial" to Roboto). Keys are also listed in `families`; values must be an installed family.
    aliases: dict[str, str] = Field(default_factory=dict, max_length=2000)
    # Captured aliases also used as local() names for a substitute's regular face.
    local_aliases: list[str] = Field(default_factory=list, max_length=2000)
    # Family names the Windows probe missed even though their base family matched (patch 0104).
    windows_suffix_exclusions: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9 -]{1,64}$")]] = Field(
        default_factory=list, max_length=32
    )
    auto_substitute: bool = False
    # The Android release whose fonts.xml builds the profile's closed fontconfig (lds.runtime.browser.android_fonts:
    # its families, aliases and fallback chains); `families` and `aliases` are then the names it gives pages.
    android: int | None = Field(default=None, ge=13, le=99)
    # Known Android weight aliases and local names found by a device probe (None: the release defaults).
    android_probe: list[Annotated[str, Field(max_length=128)]] | None = Field(default=None, max_length=128)
    # Google Play services' 3D Noto emoji fallback, when measured on the device.
    android_emoji_3d: bool = False
    # The device's faces of some `families` (Device Lab, from the snapshot's font files the library has byte for
    # byte): such a family offers only these faces, each the library file with its SHA-256 (PostScript name and file
    # in the fontconfig); the other families are accepted whole. Ignored for a family not in `families`.
    faces: list[FontFace] = Field(default_factory=list, max_length=4000)
    # Installed families accepted for fallback only, hidden under their own names (patch 0037): the device's fallback
    # fonts for scripts its family list does not name (Device Lab, from the capture's fonts.coverage).
    fallback: list[str] = Field(default_factory=list, max_length=200)
    # Only the font library's files, none of this host's (Device Lab, a device of another OS than the host's): the
    # families, their substitutes and every fallback font, emoji too, are the same on every host with that library
    library_only: bool = False
    # Families of the set that queryLocalFonts() leaves out though a page can use their names, as the device's own list
    # does (patch 0197: a Mac lists neither Courier nor Times). None: the platform's own (emulation.unlisted_families).
    unlisted: list[str] | None = Field(default=None, max_length=2000)

    @field_validator("families", "fallback", "local_aliases")
    @classmethod
    def _families(cls, v: list[str]) -> list[str]:
        if any(not _FONT_FAMILY.match(f) or f != f.strip() for f in v):
            raise ValueError('font family names: 1-128 printable characters without < > & " \\')
        return v

    @field_validator("aliases")
    @classmethod
    def _aliases(cls, v: dict[str, str]) -> dict[str, str]:
        if any(not _FONT_FAMILY.match(k) or k != k.strip() for k in (*v.keys(), *v.values())):
            raise ValueError('font family names: 1-128 printable characters without < > & " \\')
        return v


class AudioOutput(Strict):
    """Audio output the browser sees: the rate and channel count of the profile's PulseAudio server."""

    sample_rate: int = Field(ge=8000, le=192000)
    channels: int = Field(ge=1, le=8)
    # The output's callback buffer in frames (the stock --audio-buffer-size, read by Chromium's PulseAudio output):
    # AudioContext.baseLatency is max(frames, 128) / sample_rate. None: PulseAudio's own (512 frames and more).
    buffer_frames: int | None = Field(default=None, ge=128, le=8192)
    # AudioContext.outputLatency once the context runs, seconds (the device's, as captured): Chromium's silent output
    # reports it as its delay (patch 0085, feature audio_output_latency), WebKitGTK and the Windows port through
    # LDS_AUDIO_OUTPUT_LATENCY (WebKit 0076). None: the engine's own (three buffers of Chromium's; GStreamer's).
    output_latency: float | None = Field(default=None, gt=0, le=1)


# What patch 0006 accepts for a GPU string: 1..256 characters, no control characters (C0, DEL, C1).
_GPU_STRING = re.compile(r"[^\x00-\x1f\x7f-\x9f\ud800-\udfff]{1,256}")


def _gpu_strings(*values: str | None) -> list[str]:
    given = [v for v in values if v is not None]
    if any(not _GPU_STRING.fullmatch(v) for v in given):
        raise ValueError("GPU strings are 1-256 printable characters")
    return given


class WebGPUIdentity(Strict):
    vendor: str | None = None
    architecture: str | None = None
    device: str | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _strings(self) -> WebGPUIdentity:
        _gpu_strings(self.vendor, self.architecture, self.device, self.description)
        return self


class GPUPowerIdentity(Strict):
    """The GPU a WebGL context or WebGPU adapter of one powerPreference reports (patch 0126), the default's strings
    where None: a Mac's second GPU, which Chrome there sorts by the preference (Windows' gives every one the same)."""

    unmasked_vendor: str | None = None
    unmasked_renderer: str | None = None
    webgpu: WebGPUIdentity | None = None

    @model_validator(mode="after")
    def _strings(self) -> GPUPowerIdentity:
        _gpu_strings(self.unmasked_vendor, self.unmasked_renderer)
        return self


class WebGLIdentity(Strict):
    """GPU identity pages are told (LDS patch 0006). host: the real strings; masked: generalised, the strings,
    GPUAdapterInfo, limits and extensions of a representative GPU of this machine's vendor and generation
    (gpu_buckets.json; on SwiftShader the software bucket), set at launch; device: the strings below, e.g. captured
    from the user's own device. Reported values: rendering and precision stay this machine's (or SwiftShader's)."""

    mode: Literal["host", "masked", "device"] = "host"
    vendor: str | None = None  # getParameter(VENDOR)
    renderer: str | None = None  # getParameter(RENDERER)
    unmasked_vendor: str | None = None  # WEBGL_debug_renderer_info
    unmasked_renderer: str | None = None
    webgpu: WebGPUIdentity | None = None  # GPUAdapterInfo
    power: dict[Literal["low-power", "high-performance"], GPUPowerIdentity] | None = None  # patch 0126

    @model_validator(mode="after")
    def _strings(self) -> WebGLIdentity:
        w = self.webgpu or WebGPUIdentity()
        given = _gpu_strings(self.vendor, self.renderer, self.unmasked_vendor, self.unmasked_renderer)
        if self.mode == "device" and not given + _gpu_strings(w.vendor, w.architecture, w.device, w.description):
            raise ValueError("GPU identity 'device' needs at least one string")
        return self


# media::GetCodecName names of Chromium 157 (patch 0022 checks the same list)
MediaCodec = Literal["h264", "hevc", "vc1", "mpeg2video", "mpeg4", "theora", "vp8", "vp9", "av1", "dolbyvision"]
WebRtcPolicy = Literal[
    # LDS decides at every start: UDP takes the route TCP takes. Direct, WireGuard/OpenVPN and a proxy namespace
    # relaying UDP: default_public_interface_only (the default route only, no local addresses); a SOCKS5 proxy whose UDP
    # the LDS relay carries: the same through the relay; any other proxy: disable_non_proxied_udp (no UDP at all)
    "auto",
    "default",
    "default_public_and_private_interfaces",
    "default_public_interface_only",
    "disable_non_proxied_udp",
    "off",  # no RTCPeerConnection (patch 0009, --lds-webrtc-off); the pref is disable_non_proxied_udp
]


class BrowserEnvironmentConfig(Strict):
    schema_version: int = 1
    user_agent: str | None = Field(default=None, max_length=512)
    client_hints: ClientHints | None = None
    languages: list[str] = Field(default_factory=lambda: ["en-US", "en"], min_length=1, max_length=16)
    locale: str | None = None
    # The OS's own language and region where the browser's languages do not name it (an exit's country: es-MX where
    # Chrome's default list is es-419, es): the keyboard layout a person there has. None: the first language.
    system_locale: str | None = None
    # Everything a page ties to a place follows the exit of the profile's route: at every start the
    # time zone, geolocation, languages (Accept-Language too) and Intl locale are the located exit country's (the
    # proxy's, else this machine's IP; lds.services.exit_locale), whatever the fields above say. Off: the fields apply.
    follow_exit: bool = True
    # An explicit zone; without one, every start takes the zone the network check located the exit in (the profile
    # network's last check; without a network, this machine's exit check) through TZ and --lds-timezone, and this
    # machine's zone only while none is located (validation says so): a zone is location state.
    timezone: str | None = None
    viewport: Size | None = None
    # A phone's view in device pixels (patch 0130, --lds-viewport-px): Chrome on Android lays a page out in its
    # screen's pixels, so its visual viewport is fractional (a Pixel 9a's 1080x1915 at 2.625: 411.43x729.52 CSS px),
    # which the whole-DIP viewport above (1079x1914) misses. None: the viewport's DIPs.
    viewport_pixels: Size | None = None
    screen: Size | None = None
    device_scale_factor: float | None = Field(default=None, ge=0.5, le=5)
    mobile: bool = False
    touch: bool | None = None
    max_touch_points: int = Field(default=5, ge=1, le=16)
    # patch 0041: screen.availLeft/Top/Width/Height, the screen without the device's menu bar, dock or
    # taskbar (--lds-screen-avail; None: emulation.screen_avail, a class's or the whole screen), and
    # ScreenDetailed.label / isInternal (getScreenDetails(), behind the window-management permission; None / False:
    # this host's).
    screen_avail: ScreenArea | None = None
    screen_label: str | None = Field(default=None, min_length=1, max_length=128)
    screen_internal: bool = False
    # Patch 0041: with --lds-screen pages see one screen (isExtended false, no change event from this host's
    # monitors); `screens` the device's several (--lds-screens: getScreenDetails(), isExtended true), the current one
    # the profile's screen. screen_rotation: screen.orientation.angle at the start (--lds-screen-rotation; the
    # screen and viewport are as the device had them at that angle); a phone turns later with the rotate command.
    screens: list[ScreenDetail] | None = Field(default=None, min_length=2, max_length=8)
    screen_rotation: Literal[0, 90, 180, 270] | None = None
    # A desktop browser window's outer size and position (outerWidth/outerHeight, screenX/screenY; stock --window-size
    # and --window-position). None: the viewport's size where the X server puts it. A phone's window is its screen.
    window: ScreenArea | None = None
    # A phone browser's toolbar shown above the page (CSS px: lvh is svh plus it) and its on-screen keyboard
    # (visualViewport.height shrinks by it while an editable the person tapped has the focus). None: Chrome on
    # Android's (emulation.BROWSER_CONTROLS, VIRTUAL_KEYBOARD) for a phone of that platform, none otherwise.
    browser_controls: int | None = Field(default=None, ge=1, le=200)
    virtual_keyboard: int | None = Field(default=None, ge=1, le=2000)
    # matchMedia (pointer)/(hover) of the primary input and (any-pointer)/(any-hover) of all of them,
    # e.g. a touch laptop's "fine", ["fine", "coarse"]; None: from touch (a touch screen: coarse, no hover) or the
    # host's.
    pointer: Literal["fine", "coarse", "none"] | None = None
    hover: bool | None = None
    any_pointer: list[Literal["fine", "coarse"]] | None = Field(default=None, max_length=2)
    any_hover: bool | None = None
    # A phone's touches from the mouse (patch 0042); None: emulation.TOUCH_INPUT for a touch-screen phone
    touch_input: TouchInput | None = None
    # patch 0043: navigator.keyboard.getLayoutMap(), {code: key}; {} a device with no layout to report
    # (Chrome on Android); None: Android's {} for an Android phone, else this host's
    keyboard_layout: dict[str, str] | None = Field(default=None, max_length=512)
    # patches 0044-0048: the device's sensors, battery, link, cameras' facing, voices and WebAuthn
    # answers. None: the class's (emulation.sensors, battery_status, connection, camera_facing, speech_voices,
    # webauthn: a phone's sensors at rest, battery on discharge and Wi-Fi; a desktop without sensors, on mains), never
    # this machine's.
    sensors: SensorSet | None = None
    battery_status: BatteryStatus | None = None
    connection: Connection | None = None
    # camera names -> which way each looks: the profile's camera (its v4l2loopback card label) by its name, else as the
    # device's front camera (a captured map names the device's own cameras)
    camera_facing: dict[str, Literal["user", "environment"]] | None = Field(default=None, max_length=16)
    # camera names -> the modes each offers, [[width, height, fps], ...] (a capture's, Device Lab), the default first:
    # a Chromium file camera's formats (patch 0067); None: the camera file's own one
    camera_formats: dict[str, list[tuple[int, int, float]]] | None = Field(default=None, max_length=16)
    # camera names -> the device camera's ImageCapture state as patch 0096 takes it ({capabilities, settings, photo}
    # by the Web names: exposure, ISO, focus, white balance, zoom, torch, red eye, photo sizes, fill light; a capture's,
    # Device Lab); None: a file camera with none of them, its photo the track's size
    camera_photo: dict[str, dict[str, Any]] | None = Field(default=None, max_length=16)
    speech_voices: list[SpeechVoice] | None = Field(default=None, max_length=512)
    webauthn: WebAuthnAnswers | None = None
    # patch 0049: the device's media support, display and platform UI. None: the class's
    # (emulation.display_color, scrollbars, wheel_delta, editing, barcode_formats, xr_modes, physical_memory,
    # icu_data, media_caps: a phone's, a Mac's or a Windows PC's), never this machine's. codecs_deny and system_colors
    # come from a capture only (no class value: this build's own). editing: Blink's editing behaviour (selection and
    # caret movement) of a platform; scrollbars "overlay": they take no room (a Mac with a trackpad; a phone always);
    # wheel_delta: pixels one wheel notch scrolls (WheelEvent.deltaY; 100 on Windows); physical_memory: the device's
    # memory in MiB, which V8 sizes its heap from (performance.memory.jsHeapSizeLimit). icu_data selects the build's
    # default, Android or extended desktop locale set. codecs_deny lists media::GetCodecName names the device lacks.
    # media_caps is keyed by codec name.
    display_color: DisplayColor | None = None
    system_colors: dict[Literal["light", "dark"], dict[str, str]] | None = None
    # Patch 0033 (--lds-system-fonts, with Windows' text): font: menu, status-bar, small-caption... as the device's
    # Chrome computes them; None: Chrome on Windows' defaults (emulation.WINDOWS_SYSTEM_FONTS)
    system_fonts: (
        dict[Literal["caption", "icon", "menu", "message-box", "small-caption", "status-bar"], SystemFont] | None
    ) = None
    scrollbars: Literal["overlay", "classic"] | None = None
    wheel_delta: int | None = Field(default=None, ge=1, le=1000)
    editing: Literal["mac", "win", "unix", "android", "chromeos"] | None = None
    barcode_formats: list[BarcodeFormat] | None = Field(default=None, max_length=14)  # []: a detector that knows none
    chrome_app: bool | None = None  # an Android browser whose pages have chrome.app, which Chrome's there have not
    # Permissions policy features the device's browser itself allows no page (patch 0199, --lds-policy-denied)
    policy_denied: list[Annotated[str, Field(pattern=r"^[a-z0-9-]{1,64}$")]] | None = Field(default=None, max_length=64)
    xr_modes: list[Literal["immersive-vr", "immersive-ar"]] | None = Field(default=None, max_length=2)
    physical_memory: int | None = Field(default=None, ge=256, le=1048576)
    icu_data: Literal["android", "common", "edge"] | None = None
    codecs_deny: list[str] | None = Field(default=None, max_length=32)
    # Extra MimeUtil containers registered by the device's browser (patch 0134, --lds-media-containers): e.g.
    # audio/3gpp on Edge on Windows. None: upstream Chromium's container list.
    media_containers: list[Literal["audio/3gpp"]] | None = Field(default=None, max_length=8)
    # One character per measured size/rate (devicelab.resolve.media_grid). x means unknown.
    media_grid: (
        dict[
            Annotated[
                str, Field(pattern=r"^(decode|encode_record|encode_webrtc|hw_decode|hw_encode)/[a-z0-9_]{1,16}$")
            ],
            Annotated[str, Field(pattern=r"^[xsSeE01-]{8}$")],
        ]
        | None
    ) = Field(default=None, min_length=1, max_length=64)
    # The configurations (AVCDecoderConfigurationRecord, hexadecimal) that the device's hardware gives H.264 in the
    # Baseline and the High profile. None: another device's of the system, where media_grid has a hardware encoder.
    hardware_video: list[Annotated[str, Field(pattern=r"^(?:[0-9a-f]{2}){16,256}$")]] | None = Field(
        default=None, min_length=2, max_length=2
    )
    media_caps: dict[str, MediaCap] | None = Field(default=None, max_length=16)
    # The device's WebRTC video codecs (a capture's RTCRtpSender/RTCRtpReceiver.getCapabilities('video') without RTX,
    # RED and FEC): {"send": [[name, fmtp], ...], "receive": [...]}. Patch 0087 (--lds-webrtc-codecs) offers only this
    # build's codecs that are one of them (name and profile); a codec only the device has stays missing. None: this
    # build's own.
    webrtc_codecs: dict[Literal["send", "receive"], list[tuple[str, str]]] | None = None
    hardware_concurrency: int | None = Field(default=None, ge=1, le=256)
    # navigator.cpuPerformance (Chromium): Chrome's CPU class 1 low, 2 mid, 3 high, 4 ultra, the profile pref
    # cpu_performance_tier_override. None: the class Chrome gives hardware_concurrency (emulation.cpu_performance)
    cpu_performance: int | None = Field(default=None, ge=1, le=4)
    # V8's stack in KB (--js-flags=--stack-size): the device's JS stack, how deep a recursion goes (ARM64 frames are
    # bigger than x86-64's); only below V8's default 984
    js_stack_kb: int | None = Field(default=None, ge=128, le=984)
    # V8 on x86-64 pads every JS frame to the size ARM64's 16-byte stack alignment gives it (patch 0115,
    # --js-flags=--lds-arm64-frames): an ARM device's recursion depth for every function, cold or warmed up
    js_arm64_frames: bool = False
    device_memory: float | None = Field(default=None)
    platform: str | None = Field(default=None, max_length=64)
    vendor: str | None = Field(default=None, max_length=128)  # navigator.vendor (patch 0008, --lds-vendor)
    color_depth: int | None = Field(default=None)
    color_scheme: Literal["light", "dark", "no-preference"] | None = None
    reduced_motion: Literal["reduce", "no-preference"] | None = None
    forced_colors: Literal["active", "none"] | None = None
    geolocation: Geolocation | None = None
    # every profile: WebRTC on, never UDP around a proxy, UDP where TCP goes; "off" breaks video calls
    webrtc_policy: WebRtcPolicy = "auto"
    # a page's STUN request the profile's proxy does not carry (no UDP, or UDP to some ports only; the LDS relay,
    # lds.network.udp_relay.StunPlan). exit_ip: it gets a server-reflexive candidate with the exit's
    # IP, the real mapped address from a STUN server on a port the proxy carries, else the exit check's IP; hide: no
    # server-reflexive candidate (the older behaviour). A site's own STUN server can see no request reached it.
    webrtc_no_udp: Literal["exit_ip", "hide"] = "exit_ip"
    # IP family of the profile's connections. auto: the browser's own choice (IPv6 where the host has it). ipv4: names
    # resolve to A records only and nothing connects over IPv6 (LDS patch --lds-ipv4-only, feature ipv4_only; in proxy
    # mode the LDS gateway refuses IPv6 targets and the proxy resolves names), and WebRTC gathers no IPv6 candidates
    # (stock field trial WebRTC-IPv6Default), so HTTP and STUN leave through the same IPv4 address. None: LDS decides at
    # every start (consistency.ip_family): ipv4 where WebRTC can show an address on this machine's or a direct route.
    ip_family: Literal["auto", "ipv4"] | None = None
    # The profile's LDS gateway refuses connections to domains of the imported block lists (Settings → Network);
    # proxy networks only. POST /profiles turns it on for new profiles (NEW_PROFILE_ENV).
    block_trackers: bool = False
    # false: Chromium's --disable-quic (no HTTP/3). Through a proxy stock Chromium uses no QUIC; an LDS build with
    # quic_udp_relay sends it through a SOCKS5 proxy's UDP (--lds-quic-relay, with the WebRTC relay in relay mode).
    quic: bool = True
    # The TCP SYN sites read (passive OS fingerprinting: p0f, JA4T). auto: the presented OS's TTL, window, window
    # scale, timestamps and option layout (Windows, macOS, iOS, Android; lds.network.tcpfp) where the profile's traffic
    # leaves through its network namespace (OS isolation on WireGuard/OpenVPN: lds-helper's sysctls and tc eBPF);
    # host: this host's own SYN (its OS's stack). Through a proxy the site sees the proxy server's SYN either way.
    tcp_fingerprint: Literal["auto", "host"] = "auto"
    # An Android profile's Wi-Fi SYN window scale: vendors size tcp_rmem themselves (the capture page's echo: Pixel 8,
    # Xiaomi 9, Samsung 10; lds.network.tcpfp). None: Android's own on Wi-Fi (8), 9 on mobile data. Device Lab sets
    # the device's captured one. Ignored for the other OSes.
    tcp_window_scale: Literal[8, 9, 10] | None = None
    # None leaves Chromium's minimum TLS version at its default.
    tls_min_version: Literal["tls1.2", "tls1.3"] | None = None
    # The ClientHello's Trust Anchor IDs extension (0xca34, Chromium's stock feature TLSTrustAnchorIDs): False sends
    # none, as Brave and Samsung Internet (16 extensions where Chrome 158 has 17). None: off for a Brave or Samsung
    # Internet brand or UA token, else the build's own (on). Device Lab sets the device's captured ClientHello's.
    tls_trust_anchor_ids: bool | None = None
    # auto: this machine's GPU, or SwiftShader (software rendering) when this build showed no hardware WebGL here
    # (the probe at build registration, lds.runtime.browser.gpu); gpu: always the GPU (no switch: stock).
    webgl: Literal["auto", "gpu", "swiftshader", "disabled"] = "auto"
    webgl_caps: WebGLCaps | None = None
    # Active WebGL contexts a page may hold before Chromium loses the oldest (patch 0021, --lds-webgl-max-contexts):
    # Chrome has 16, on Android 8; workers keep 4. None: the build's own.
    webgl_max_contexts: int | None = Field(default=None, ge=1, le=64)
    # Video codecs the device decodes in hardware (patch 0022, --lds-media-hw: MediaCapabilities.decodingInfo
    # powerEfficient for the codecs this build decodes); [] none; None: this host's own answer.
    media_hw: list[MediaCodec] | None = None
    # What mediump and lowp compute with on SwiftShader: WebGL shaders and the GPU 2D canvas
    # (Skia's half). fp16: every such result rounded to binary16 (patch 0024, --lds-swiftshader=fp16), as mobile GPUs
    # compute; highp: computed and reported as highp (stock --disable-angle-features=enablePrecisionQualifiers,
    # patch 0024 reports it), as desktop and Apple GPUs. None: LDS decides at every start (shader_precision()): fp16
    # for a profile that shows Android, highp otherwise. A host GPU computes at its own precision.
    shader_precision: Literal["fp16", "highp"] | None = None
    # WebGL drawing on SwiftShader as the device's GPU class: dithering, filtering weights, transcendental
    # functions; None: LDS's choice for every field. A host GPU draws its own way.
    webgl_render: WebGLRender | None = None
    fonts: FontSet | None = None
    audio_output: AudioOutput | None = None
    webgl_identity: WebGLIdentity | None = None
    # Device Lab: the captured device's own state of web APIs (Blink runtime features of emulation.API_FEATURES), over
    # the presented platform's set: its browser's field trials and build can differ from the json5 statuses.
    api_features: dict[str, bool] | None = None
    # Canvas/WebGL exports and offline audio: "device" is the original output; "profile" adds the LDS noise keyed by
    # noise_seed only, so it is the same on every site, reload and session, and differs between profiles (patch 0007).
    noise: Literal["device", "profile"] = "device"
    noise_seed: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")  # drawn by LDS when a profile is created
    # With noise "profile", getImageData gets the exports' noise too (patch 0059, --lds-farbling-readback; WebKit 0048,
    # LDS_NOISE_READBACK); False: getImageData stays exact. On for a new profile (NEW_PROFILE_ENV).
    noise_readback: bool = False
    # Opt-in: Skia without the CPU's own code paths and a software 2D canvas (stock --disable-skia-runtime-opts and
    # --disable-accelerated-2d-canvas): canvas output depends less on the host's CPU and GPU, drawing is slower.
    portable_rendering: bool = False
    # The device class's CPU raster code paths (patch 0031, --lds-raster-arch): canvas drawn on the CPU computes as on
    # an arm64 device (Skia's NEON code, bit for bit) or with a fixed x86-64 level instead of this host's CPUID; and
    # the device OS's sin/cos/sincos (patch 0032, --lds-libm: Android's bionic; cr, patch 0056: CORE-MATH's correctly
    # rounded log10f, log2f, powf and exp2f, a Mac's stand-in for Apple's libm). None: the identity's
    # (emulation.raster_arch and emulation.libm).
    raster_arch: Literal["arm64", "x64-ml3", "x64-ml4"] | None = None
    # The CPU vendor whose x86 reciprocal estimates (RCPPS, RSQRTPS) canvas blending on x86-64-v3 code paths and the
    # Opus encoder compute with (patch 0071, --lds-raster-vendor: bit-exact models of Intel's and AMD's). None: an
    # Intel Mac's Intel, else this host's CPU (emulation.raster_vendor).
    raster_vendor: Literal["intel", "amd"] | None = None
    libm: Literal["bionic", "cr"] | None = None
    # The device class's WebAudio code paths (patch 0034, --lds-audio-arch): OfflineAudioContext, AnalyserNode and
    # the output compute as on an arm64 device (Blink's NEON branches and RustFFT's NEON planner, on a model of the
    # AArch64 instructions), on an Apple Silicon Mac (arm64-apple, patch 0056: the same with the Mac's vDSP_deq22D
    # Biquad) or with fixed x86-64 code paths (AVX, SSE4.1) instead of this host's CPUID; the C library's exp, log, pow
    # and the rest come with libm. None: the identity's (emulation.audio_arch).
    audio_arch: Literal["arm64", "arm64-apple", "x64-avx", "x64-sse41"] | None = None
    # The default NaN of the device's CPU (patch 0036, --lds-arm-default-nan): with "arm" float typed arrays and
    # DataViews store ARM's default NaN (sign bit clear) where this x86 host's arithmetic made its own (sign bit set),
    # the byte a page reads for the architecture (127 on ARM, 255 on x86). None: the identity's (emulation.default_nan).
    default_nan: Literal["arm", "x86"] | None = None
    # Text as Chrome on the device's OS renders and measures it (patch 0033, --lds-font-platform): its FreeType
    # parameters, text gamma and contrast, and its font metric rules. None: the identity's (emulation.font_platform).
    font_platform: Literal["android", "mac", "win"] | None = None
    # Device Lab: the device-class switches a profile leaves out, so that output is this host's own:
    # raster (canvas: --lds-raster-arch, --lds-raster-vendor; WebKit 0038's portable Skia), audio (--lds-audio-arch;
    # WebKit's DSP layout), libm (--lds-libm; WebKit's math library), nan (--lds-arm-default-nan; WebKit's canonical
    # NaN), webgl (SwiftShader's render class and mediump precision: --lds-swiftshader-render, fp16, highp, dithering)
    host_classes: list[Literal["raster", "audio", "libm", "nan", "webgl"]] = Field(default_factory=list)
    # Text rendering: portable, LDS's stack (FreeType with the presented OS's parameters,
    # --lds-font-platform, the same on every host); system, this host's native one: CoreText on macOS, DirectWrite on
    # Windows (--lds-font-render=system, LDS_FONT_RENDER: build feature font_render_system), the host's fontconfig and
    # FreeType settings on Linux (no --lds-font-platform)
    font_render: Literal["portable", "system"] = "portable"
    # The surfaces profile noise covers: None, every one (patch 0007); a list, only those
    # (--lds-noise-surfaces, LDS_NOISE_SURFACES: build feature noise_surfaces)
    # audio_realtime (with audio; patch 0086, WebKit 0077, feature noise_audio_realtime): the audio rule also on the
    # inputs a page reads in a realtime AudioContext (AnalyserNode, ScriptProcessor, AudioWorklet), never on what
    # plays, records or goes to WebRTC; without it a realtime context's inputs stay exact
    noise_surfaces: list[Literal["canvas", "webgl", "audio", "audio_realtime"]] | None = None
    # Device Lab's microphone (lab profile audio.input): "none" unlists the device's microphones in a WebKit session
    audio_input: Literal["file", "live", "none"] = "file"
    # CPU throttling of every page's main thread and workers alike (patch 0070, --lds-cpu-throttling; audio and GPU
    # threads are not slowed).
    cpu_throttling_rate: float | None = Field(default=None, ge=1, le=20)
    # The GPU process (WebGL, WebGPU and 2D canvas rendering; on a host without a GPU, SwiftShader's threads) under a
    # cgroup v2 cpu.max of 1/rate of this host's CPUs (lds.platform.linux.cgroup.gpu_cgroup; Linux, where systemd
    # delegates a cgroup to LDS). Device Lab calibrates the rate on the GPU benchmarks. None: not limited.
    gpu_throttling_rate: float | None = Field(default=None, ge=1, le=20)
    # Pages behave as if they stayed in front: no blur/visibility change when the tab goes to the background,
    # the window is minimized or loses focus (focus emulation, no background throttling, and with the
    # LDS-patched Chromium document.visibilityState stays "visible").
    keep_active: bool = False
    # Chromium's own background requests (component updates, variations, extension updates) off with its standard
    # switches. A per-profile choice: False is the browser's own behaviour; the API/editor gives a new profile True.
    disable_background_networking: bool = False
    # Motion sensors (Generic Sensor API, devicemotion/deviceorientation) denied through Chromium's permission system.
    block_sensors: bool = False
    # Privacy protections (defaults: the browser's own behaviour). webgpu "disabled": no adapter (Chromium feature
    # WebGPUService off). battery "fixed": plugged in and fully charged, no events (patch 0009); "host": the device's
    # battery_status (patch 0045; this machine's battery is never read with it). netinfo "4g": NetworkInformation
    # and the ECT/RTT/Downlink hints from Chromium's typical 4G values (--force-effective-connection-type).
    # strip_tracking_params: known click IDs and utm_* off top-level navigations (patch 0010). global_privacy_control:
    # Sec-GPC and navigator.globalPrivacyControl (Chromium feature). do_not_track: DNT and navigator.doNotTrack (the
    # Chromium pref, written before each launch; None leaves the profile's own setting).
    webgpu: Literal["gpu", "disabled"] = "gpu"
    # WebGPU of the profile's device (patch 0028): features allow-list, limits lowered, preferred canvas
    # format. On a machine without a GPU (WebGL on SwiftShader) every launch with WebGPU on gets SwiftShader's Vulkan
    # adapter at Chromium's safe level (--lds-webgpu-software), reported as a GPU's for a masked or device identity.
    webgpu_caps: WebGPUCaps | None = None
    battery: Literal["host", "fixed"] = "host"
    netinfo: Literal["host", "4g"] = "host"
    strip_tracking_params: bool = False
    global_privacy_control: bool = False
    do_not_track: bool | None = None
    # navigator.languages only the first of the languages, Accept-Language all of them (Chromium feature
    # ReduceAcceptLanguage: Vanadium's default, its patch 0134). Device Lab sets it where a capture shows it.
    reduce_accept_language: bool = False
    # navigator.pdfViewerEnabled and the five PDF plugins (Chrome's pref plugins.always_open_pdf_externally off). None:
    # the identity OS's Chrome (Android's none); Device Lab sets the device's (Chrome 157 on Android 17 has them,
    # Vanadium turns them off: its patch 0121).
    pdf_viewer: bool | None = None
    # Permissions the device's browser denies by default (Chromium content settings blocked, Default/Preferences):
    # Device Lab's from a capture's denied states (Vanadium's sensors and background sync, the user's location); the
    # profile's own permissions win.
    blocked_permissions: list[BlockablePermission] | None = Field(default=None, max_length=32)
    # None: headed on the host's display, else on an LDS-managed Xvfb, headless only without either; True: headless
    headless: bool | None = None
    # The device's frame rate (begin frames: painting and requestAnimationFrame): exactly N per second with patch 0049
    # (--lds-frame-rate, feature frame_rate: a 120 Hz device above this host's 60 too); with patch 0016 alone
    # (--lds-max-fps, feature max_fps) at most N: a host that draws slower keeps its own rate. Device Lab sets the
    # device's.
    max_fps: int | None = Field(default=None, ge=1, le=1000)
    # Protected content (EME, DRM video). None or False (the default): blocked, as Chrome's "Don't allow
    # sites to use content protection services" (pref webkit.webprefs.encrypted_media_enabled false: Widevine is
    # rejected, Clear Key plays), any build. True: allowed, with the Widevine CDM, which only a build whose
    # lds-build.json lists the feature widevine (args.gn enable_widevine = true) has; elsewhere refused (UNSUPPORTED).
    enable_widevine: bool | None = None
    # A profile without its own camera, microphone or speakers lists its device class's built-in ones
    # (emulation.CLASS_DEVICES: a Windows laptop's, a MacBook Pro's, by the names their OS gives them), the camera black
    # (a closed privacy shutter), the microphone silent; False: none (never this machine's devices). The desktop
    # Windows and macOS templates set it.
    class_devices: bool = False

    @field_validator("languages")
    @classmethod
    def _langs(cls, v: list[str]) -> list[str]:
        for lang in v:
            if not _LANG.match(lang):
                raise ValueError(f"invalid language tag: {lang!r}")
        return v

    @field_validator("locale", "system_locale")
    @classmethod
    def _locale(cls, v: str | None) -> str | None:
        if v is not None and not _LANG.match(v):
            raise ValueError(f"invalid locale: {v!r}")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not re.fullmatch(r"[A-Za-z0-9_+\-/]{1,64}", v):
            raise ValueError("invalid timezone")
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown IANA timezone {v!r}") from e
        return v

    @field_validator("device_memory")
    @classmethod
    def _mem(cls, v: float | None) -> float | None:
        # navigator.deviceMemory buckets of any Chrome version; the validator narrows them per version/OS.
        if v is not None and v not in (0.25, 0.5, 1, 2, 4, 8, 16, 32):
            raise ValueError("device_memory must be one of 0.25, 0.5, 1, 2, 4, 8, 16, 32")
        return v

    @field_validator("color_depth")
    @classmethod
    def _depth(cls, v: int | None) -> int | None:
        # ui/display/display.cc: Chrome reports 24, or 30 on an HDR display - nothing else.
        if v is not None and v not in (24, 30):
            raise ValueError("color_depth must be 24 or 30 (HDR): Chrome reports no other value")
        return v

    @field_validator("screen_label")
    @classmethod
    def _label(cls, v: str | None) -> str | None:
        # patch 0041 refuses more than 128 UTF-8 bytes or a control character (--lds-screen-label)
        if v is not None and (len(v.encode()) > 128 or any(ord(c) < 0x20 or c == "\x7f" for c in v)):
            raise ValueError("screen_label must be at most 128 bytes of text without control characters")
        return v

    @field_validator("screens")
    @classmethod
    def _screens(cls, v: list[ScreenDetail] | None) -> list[ScreenDetail] | None:
        if v is not None and (sum(s.current for s in v) != 1 or sum(s.primary for s in v) != 1):
            raise ValueError("screens: exactly one is current and one primary")
        return v

    @field_validator("keyboard_layout")
    @classmethod
    def _layout(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        # patch 0043's shape (--lds-keyboard-layout): KeyboardEvent.code names and the keys they give
        for code, key in (v or {}).items():
            if not re.fullmatch(r"[!-~]{1,32}", code) or not 1 <= len(key.encode()) <= 16:
                raise ValueError(
                    f"keyboard_layout {code!r}: a code of 1..32 printable characters, a key of 1..16 bytes"
                )
        return v

    @field_validator("camera_facing")
    @classmethod
    def _cameras(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        if v is not None and any(not 1 <= len(name.encode()) <= 127 for name in v):  # patch 0046's limit
            raise ValueError("camera names are 1..127 bytes")
        return v

    @field_validator("camera_formats")
    @classmethod
    def _formats(
        cls, v: dict[str, list[tuple[int, int, float]]] | None
    ) -> dict[str, list[tuple[int, int, float]]] | None:
        for name, modes in (v or {}).items():  # patch 0067's limits
            if not 1 <= len(name.encode()) <= 127 or not 1 <= len(modes) <= 32:
                raise ValueError("camera names are 1..127 bytes, each with 1..32 modes")
            bad = (w % 2 or h % 2 or not (2 <= w <= 8192 and 2 <= h <= 8192 and 1 <= fps <= 120) for w, h, fps in modes)
            if any(bad):
                raise ValueError("a camera mode is an even width and height of 2..8192 and 1..120 fps")
        return v

    @field_validator("camera_photo")
    @classmethod
    def _photo(cls, v: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]] | None:
        # patch 0096's shape: at most the three parts, a camera's state well under its 16 KiB
        for name, state in (v or {}).items():
            if not 1 <= len(name.encode()) <= 127 or not set(state) <= {"capabilities", "settings", "photo"}:
                raise ValueError("camera_photo: camera names of 1..127 bytes, each {capabilities, settings, photo}")
            if len(json.dumps(state)) > 16384:
                raise ValueError("camera_photo: a camera's state is at most 16 KiB")
        return v

    @field_validator("system_colors")
    @classmethod
    def _system_colors(cls, v: dict[str, dict[str, str]] | None) -> dict[str, dict[str, str]] | None:
        # patch 0049's shape (--lds-system-colors): at most 64 keywords per scheme, RRGGBBAA in lowercase hex
        for colors in (v or {}).values():
            if len(colors) > 64 or any(
                not SYSTEM_COLOR.fullmatch(k) or not re.fullmatch(r"[0-9a-f]{8}", c) for k, c in colors.items()
            ):
                raise ValueError("system_colors: at most 64 lowercase CSS keywords per scheme, each RRGGBBAA hex")
        return v

    @field_validator("barcode_formats", "xr_modes", "codecs_deny", "media_containers")
    @classmethod
    def _distinct(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and len(set(v)) != len(v):
            raise ValueError("the list must not repeat a name")
        return v

    @field_validator("media_containers")
    @classmethod
    def _media_containers(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and not v:
            raise ValueError("media_containers: at least one container name when set")
        return v

    @field_validator("codecs_deny")
    @classmethod
    def _codecs(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and (not v or any(not CODEC.fullmatch(c) for c in v)):
            raise ValueError("codecs_deny: 1..32 codec names as Chromium spells them (h264, hevc, av1, ac3, ...)")
        return v

    @field_validator("media_grid")
    @classmethod
    def _media_grid(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        for key, cells in (v or {}).items():
            if set(cells) - set("x01" if key.startswith("hw_") else "xsSeE-"):
                raise ValueError("invalid media_grid row for this query")
        return v

    @field_validator("media_caps")
    @classmethod
    def _media_caps(cls, v: dict[str, MediaCap] | None) -> dict[str, MediaCap] | None:
        if v is not None and (not v or any(not CODEC.fullmatch(c) for c in v)):
            raise ValueError("media_caps: 1..16 video codec names as Chromium spells them (h264, vp9, av1, ...)")
        return v

    @field_validator("user_agent")
    @classmethod
    def _ua(cls, v: str | None) -> str | None:
        if v is not None and any(c in v for c in "\r\n\0"):
            raise ValueError("user_agent must be a single line")
        return v

    @model_validator(mode="after")
    def _effective_locale(self) -> BrowserEnvironmentConfig:
        if self.locale is None:
            self.locale = self.languages[0]
            # derived, not set: a PATCH that leaves the locale out must not write languages[0] of the schema default
            self.__pydantic_fields_set__.discard("locale")
        return self


def expand_version(text: str, version: str) -> str:
    major = version.split(".", 1)[0]
    return text.replace("{major}", major).replace("{full}", version)


def resolve_for_build(env: BrowserEnvironmentConfig, version: str) -> BrowserEnvironmentConfig:
    """Substitute `{major}`/`{full}` placeholders with the actual browser version."""
    data = env.model_dump()
    if data.get("user_agent"):
        data["user_agent"] = expand_version(data["user_agent"], version)
    ch = data.get("client_hints")
    if ch:
        for field in ("brands", "full_version_list"):
            for b in ch[field] or []:
                b["version"] = expand_version(b["version"], version)
        ch["platform_version"] = expand_version(ch["platform_version"], version)
        if ch["full_version_list"] is None and ch["full_version"] is None and ch["brand"] in (None, "Google Chrome"):
            from lds.services import chrome_releases  # lists left to the build: a version Chrome there runs

            plat_key = chrome_releases.platform_key(
                ch["platform"], ch["architecture"], ch["bitness"], env.user_agent or ""
            )
            major = version.split(".", 1)[0]
            ch["full_version"] = chrome_releases.most_served(int(major), plat_key) if major.isdigit() else None
    return BrowserEnvironmentConfig.model_validate(data)
