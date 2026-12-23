"""Validation engine: pure functions over snapshot documents and lab profiles."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from lds.core.errors import LdsError
from lds.devicelab import stats as st
from lds.devicelab.noise import PROBES, SURFACES, browser_noise
from lds.devicelab.schemas import (
    MAX_DOC_BYTES,
    DeviceSnapshotDoc,
    Issue,
    IssueArea,
    LabProfileCreate,
    Severity,
    ValidationReport,
    ValidationStatus,
    canonical_json,
)
from lds.schemas.environment import WEBGL_LIMITS
from lds.services.chrome_ranges import TYPICAL_DPR

if TYPE_CHECKING:
    from lds.devicelab.resolve import HostInfo

VALIDATOR_VERSION = "3"  # nested observations and iPadOS screen orientation
PROFILE_VALIDATOR_VERSION = "5"

# Parameter catalog v1: category -> name -> value type. Unknown names are only checked structurally.
CATALOG: dict[str, dict[str, str]] = {
    "platform": dict.fromkeys(
        ("os_family", "os_version", "architecture", "bitness", "model", "navigator_platform", "vendor", "user_agent"),
        "str",
    )
    | {"mobile": "bool", "form_factors": "list"},
    "cpu": {"logical_processors": "int", "device_memory_gb": "num", "model": "str", "timer_resolution_ms": "num"}
    | dict.fromkeys(("wasm", "wasm_simd", "wasm_threads", "shared_array_buffer"), "bool")
    | {"math": "dict", "nan_sign": "int", "libm_trig": "str"},
    "gpu": {
        f"{p}.{k}": t
        for p in ("webgl", "webgl2")
        for k, t in (
            ("available", "bool"),
            ("version", "str"),
            ("glsl_version", "str"),
            ("extensions", "list"),
            ("limits", "dict"),
        )
    }
    | dict.fromkeys(
        ("webgl.vendor", "webgl.renderer", "webgl.unmasked_vendor", "webgl.unmasked_renderer", "backend"), "str"
    )
    | {"webgl.precision": "dict", "webgpu.available": "bool", "webgpu.adapter": "dict", "webgpu.features": "list"}
    | {"webgpu.limits": "dict"}
    # collector 1.2.0: renderbuffer sample counts per format, the active WebGL context limit
    | {"webgl2.samples": "dict", "webgl.max_contexts": "int"}
    # collector 1.3.0: mantissa bits of each stage's lowp, mediump and highp arithmetic
    | {"webgl.computed_precision": "dict"}
    # collector 1.4.0: distinct coverage levels of a resolved edge per renderbuffer sample count
    | {"webgl2.msaa_levels": "dict"}
    # collector 1.5.0: getTranslatedShaderSource's language and hashes; dithering, filtering
    # weights and transcendental functions as the GPU draws them
    | dict.fromkeys(("webgl.translated_shader", "webgl.dither", "webgl.filtering", "webgl.math"), "dict")
    # collector 1.6.0: getPreferredCanvasFormat (and the adapter's subgroup sizes in webgpu.adapter)
    | {"webgpu.canvas_format": "str"},
    "display": dict.fromkeys(
        (
            "screen_width",
            "screen_height",
            "avail_width",
            "avail_height",
            "inner_width",
            "inner_height",
            "outer_width",
            "outer_height",
            "color_depth",
            "pixel_depth",
        ),
        "int",
    )
    | {"device_pixel_ratio": "num", "refresh_rate_hz": "num", "extended": "bool"}
    | dict.fromkeys(("orientation", "color_gamut", "dynamic_range"), "str")
    # collector 1.3.0: the available area's and the window's position, the screen's name, 100svh/lvh/dvh
    | dict.fromkeys(("avail_left", "avail_top", "screen_x", "screen_y", "orientation_angle"), "int")
    | {"screen_label": "str", "screen_internal": "bool", "viewport_units": "dict", "safe_area": "dict"},
    "audio": dict.fromkeys(("sample_rate", "base_latency", "output_latency"), "num")
    | dict.fromkeys(("max_channel_count", "channel_count", "output_devices"), "int")
    | {"state": "str", "offline_render_hash": "str", "offline_rates": "list", "compressor_sum": "num", "noise": "dict"}
    | {"offline_render_masked": "str"},  # collector 1.4.0: what profile noise leaves of the render
    "fonts": {"method": "str", "complete": "bool", "families": "list", "faces": "list", "candidates": "int"}
    | {"coverage": "dict"},  # collector 1.3.0: scripts and emoji the fonts draw
    "browser": dict.fromkeys(("family", "version", "engine", "language", "timezone", "locale", "pointer"), "str")
    | dict.fromkeys(("product_sub", "vendor_sub", "oscpu"), "str")
    | dict.fromkeys(("cookie_enabled", "pdf_viewer", "touch", "hover", "webdriver"), "bool")
    | {"languages": "list", "max_touch_points": "int", "color_scheme": "str", "reduced_motion": "any"}
    | {"storage_quota_mb": "num"}
    # collector 1.3.0: every input's pointer and hover, the first press, the keyboard layout
    | {"any_pointer": "list", "any_hover": "bool", "tap": "dict", "keyboard_layout": "dict"},
    # answers: collector 1.2.0, what platform APIs answer without a person
    "capabilities": {
        "apis": "dict",
        "video_codecs": "dict",
        "audio_codecs": "dict",
        "media_decoding": "dict",
        "answers": "dict",
        "webrtc_ice": "dict",
    }
    # collector 1.4.0: sensors, battery, link, media devices, voices, WebAuthn answers
    | dict.fromkeys(("sensors", "battery", "connection", "webauthn"), "dict")
    | dict.fromkeys(("media_devices", "speech_voices"), "list")
    # collector 1.5.0: media answers, EME, system colors and the platform's UI
    | dict.fromkeys(("media_caps", "eme", "system_colors", "editing", "xr", "intl", "permissions", "wheel"), "dict")
    | dict.fromkeys(("window_chrome", "barcode_formats"), "list")
    | dict.fromkeys(("scrollbar", "js_heap"), "num"),
    # collector 1.1.0: engine output on fixed recipes, and whether the browser noises readouts
    "render": dict.fromkeys(("canvas_geometry", "canvas_text"), "str")
    | dict.fromkeys(("canvas_encoders", "text_metrics", "canvas_noise"), "dict")
    | {"canvas_cpu": "dict"},  # collector 1.2.0: CPU raster
}
# Collector 1.11.0: what public fingerprinting tools read that earlier collectors did not record. A document of an
# earlier collector is complete without them.
CATALOG_1_11: dict[str, dict[str, str]] = {
    "platform": {"ua_data": "dict"},
    "cpu": {"js_engine": "dict"},
    "gpu": {"webgl.context_attributes": "dict", "webgl.extension_parameters": "dict", "webgpu.wgsl_features": "list"},
    "display": {"media_features": "dict"},
    "audio": {"buffer_integrity": "dict"},
    "fonts": {"preferences": "dict"},
    "browser": dict.fromkeys(("navigator_extras", "headless_inputs", "worker_scopes", "iframe_parity"), "dict")
    | {"timezone_engine": "dict"}
    # from a server echo, when the capture server has one
    | dict.fromkeys(("tls_hello", "http2", "http_headers", "tcp_syn", "quic_hello"), "dict"),
    "capabilities": dict.fromkeys(("global_keys", "webrtc_codecs", "intl_output", "storage_flags"), "dict"),
    "render": dict.fromkeys(("dom_rects", "emoji_metrics"), "dict"),
}
# Collector 1.11.2: Safari's -apple-system-* colors, light and dark (unsupported outside WebKit); an earlier document
# is complete without them.
CATALOG_1_11_2: dict[str, dict[str, str]] = {"capabilities": {"apple_system_colors": "dict"}}
# Collector 1.12.0: the CSS system font keywords (font: menu ...) and the device's screens (getScreenDetails(), with
# the window-management permission granted before the capture); an earlier document is complete without them.
CATALOG_1_12: dict[str, dict[str, str]] = {"fonts": {"system_keywords": "dict"}, "display": {"screens": "list"}}
# Collector 1.12.1: navigator.cpuPerformance, Chrome's CPU class (1-4; Blink only)
CATALOG_1_12_1: dict[str, dict[str, str]] = {"cpu": {"performance": "int"}}
# Collector 1.13.0: 58 media types' answers (canPlayType, MediaSource, MediaRecorder) and their hash
CATALOG_1_13: dict[str, dict[str, str]] = {"capabilities": {"media_type_answers": "dict"}}
# Collector 1.13.3: text_metrics' string measured run by run per family (which script's fallback differs)
CATALOG_1_13_3: dict[str, dict[str, str]] = {"render": {"text_scripts": "dict"}}
# Collector 1.14.0: every adapter and GPU a page reaches per powerPreference (a second GPU where one is reachable)
CATALOG_1_14: dict[str, dict[str, str]] = {"gpu": {"webgpu.adapters": "dict", "webgl.power_preference": "dict"}}
# Collector 1.18.0: the engine's default form controls (box and computed style per control, no page stylesheet)
CATALOG_1_18: dict[str, dict[str, str]] = {"render": {"form_controls": "dict"}}
# Collector 1.20.0: the font names a page can use, also beside a Local Font Access list (which leaves some out)
CATALOG_1_20: dict[str, dict[str, str]] = {"fonts": {"by_name": "list"}}
for _later in (
    CATALOG_1_11,
    CATALOG_1_11_2,
    CATALOG_1_12,
    CATALOG_1_12_1,
    CATALOG_1_13,
    CATALOG_1_13_3,
    CATALOG_1_14,
    CATALOG_1_18,
    CATALOG_1_20,
):
    for _category, _names in _later.items():
        CATALOG[_category] |= _names
_TYPES: dict[str, tuple[type, ...]] = {
    "bool": (bool,),
    "int": (int,),
    "num": (int, float),
    "str": (str,),
    "list": (list,),
    "dict": (dict,),
}
# Collector 1.19.0's "deep" part (capture/src/core/collect/deep, docs/DEEP.md there): measurements of the hardware and
# the system that the public capture page makes once, after its runs. LDS's session page does not make them, so a
# document is complete without them, and one that could not be read is no gap in a profile. An available one is an
# object.
DEEP: dict[str, tuple[str, ...]] = {
    "cpu": (
        "timers",
        "memory_curve",
        "instruction_costs",
        "core_times",
        "crypto_rates",
        "instruction_set",
        "wasm_features",
        "math_bits",
        "math_dense",
        "css_math",
        "engine_limits",
    ),
    "gpu": ("float_bits", "fixed_function", "compute_bits", "raster_order", "extra_parameters", "shader_text"),
    "display": ("frame_pacing",),
    "audio": ("buffers", "render_samples", "wave_tables", "decoded_files"),
    "fonts": ("metrics", "languages", "hyphenation"),
    "browser": (
        "interfaces",
        "scope_interfaces",
        "engine_surface",
        "icu",
        "ui_strings",
        "error_messages",
        "behaviour",
        "load_timing",
        "request_headers",
        "input_events",
        "worker_client_hints",
        "option_members",
    ),
    "capabilities": (
        "web_crypto",
        "quirks",
        "ai_availability",
        "rtc_sent",
        "rtc_stats",
        "eme_policy",
        "media_grid",
        "rtc_offer",
        "rtc_ports",
        "motion_samples",
        "video_encoder",
        "audio_encoder",
        "rtc_codecs",
        "media_devices_before",
    ),
    "render": (
        "native_controls",
        "canvas_pixels",
        "text_pixels",
        "encoded_images",
        "color_conversion",
        "image_decoders",
        "path_geometry",
    ),
}
# A browser never exposes these: "unavailable" is the expected, correct value.
NEVER_AVAILABLE = {("cpu", "model"), ("browser", "oscpu")}  # oscpu is Firefox-only; absent is normal elsewhere
# Collector 1.3.0 values a capture normally lacks: getScreenDetails() needs the window-management permission granted
# before the capture (it never asks), and a press happens only when someone taps the page.
NEVER_AVAILABLE |= {("display", "screen_label"), ("display", "screen_internal"), ("browser", "tap")}
NEVER_AVAILABLE |= {("display", "screens")}  # collector 1.12.0: the same permission
# Collector 1.5.0: a wheel notch only when the person scrolled during the capture; the APIs a
# platform's browser does not expose (BarcodeDetector off Android and macOS, WebXR and performance.memory off Blink,
# window.chrome off Chrome)
NEVER_AVAILABLE |= {("capabilities", n) for n in ("wheel", "barcode_formats", "xr", "js_heap", "window_chrome")}
# Collector 1.11.0: the network fingerprint needs a capture server with a network echo, which LDS's own servers lack
NEVER_AVAILABLE |= {("browser", n) for n in ("tls_hello", "http2", "http_headers", "tcp_syn", "quic_hello")}
NEVER_AVAILABLE |= {(category, n) for category, names in DEEP.items() for n in names}
# Benchmark suite v1.
SUITE_V1 = (
    "cpu.int_arith",
    "cpu.float_arith",
    "cpu.matmul",
    "cpu.typed_array",
    "cpu.sort",
    "cpu.memory_seq",
    "cpu.memory_random",
    "runtime.js_objects",
    "runtime.event_loop",
    "runtime.timer_latency",
    "runtime.dom",
    "runtime.async",
    "gpu.webgl_fill",
    "gpu.webgl_geometry",
    "gpu.webgl_texture",
    "gpu.frame_time",
    "audio.offline_render",
)
POW2_LIMITS = ("MAX_TEXTURE_SIZE", "MAX_CUBE_MAP_TEXTURE_SIZE", "MAX_RENDERBUFFER_SIZE", "MAX_3D_TEXTURE_SIZE")
_EXT_NAME = re.compile(r"^[A-Za-z0-9_]+$")
COLOR_DEPTHS = (8, 15, 16, 24, 30, 32, 48)
DEVICE_MEMORY = (0.25, 0.5, 1, 2, 4, 8, 16, 32)
COMMON_RATES = (8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000, 176400, 192000)
# OS names each source is compatible with: iPadOS Safari presents itself as a Mac, Android desktop mode as Linux.
_OS_ALIASES = {"ios": {"ios", "ipados"}, "ipados": {"ipados", "ios", "macos"}, "macos": {"macos", "ipados"}}
_UA_OS = (
    ("Android", {"android"}),
    ("iPhone", {"ios"}),
    ("iPad", {"ipados", "ios"}),
    ("CrOS", {"chromeos"}),
    ("Windows", {"windows"}),
    ("Macintosh", {"macos", "ipados"}),
    ("Linux", {"linux", "android", "chromeos"}),
    ("X11", {"linux", "android", "chromeos"}),
)
UNAVAILABLE_STATUSES = ("unavailable", "denied", "unsupported", "error")


class Issues(list[Issue]):
    def add(
        self,
        severity: Severity,
        area: IssueArea,
        code: str,
        message: str,
        hint: str = "",
        category: str | None = None,
        parameter: str | None = None,
    ) -> None:
        self.append(
            Issue(
                code=code,
                severity=severity,
                area=area,
                category=category,
                parameter=parameter,
                message=message,
                hint=hint,
            )
        )


def report(
    issues: list[Issue], status: ValidationStatus | None = None, version: str = VALIDATOR_VERSION
) -> ValidationReport:
    counts = Counter(i.severity for i in issues)
    if status is None:
        status = "INVALID" if counts["error"] else "PARTIALLY_VALID" if counts["warning"] else "VALID"
    return ValidationReport(
        status=status,
        issues=issues,
        validator_version=version,
        checked_at=datetime.now(UTC),
        summary={k: counts[k] for k in ("error", "warning", "info")},
    )


def _os(osf: Any) -> str | None:
    if not isinstance(osf, str) or osf == "unknown":
        return None
    return "ios" if osf == "ipados" else osf


def os_name(doc: DeviceSnapshotDoc) -> str | None:
    """The captured OS (os_family), with iPadOS folded into iOS as chrome_ranges names it."""
    return _os(doc.value("platform", "os_family"))


def stored_os(data: Any) -> str | None:
    """os_name of a stored snapshot document, read without validating the whole document (snapshot lists)."""
    obs = data.get("observations") if isinstance(data, dict) else None
    o = next((o for o in obs or [] if isinstance(o, dict) and (o.get("category"), o.get("name")) == ("platform",
              "os_family")), {})  # fmt: skip
    return _os(o.get("value") if o.get("status") in ("available", "user_declared") else None)


def validate_snapshot(
    data: DeviceSnapshotDoc | dict[str, Any], others: Iterable[DeviceSnapshotDoc] = ()
) -> ValidationReport:
    """`others`: the device's other captures, which show a browser's own noise where the capture has no probe for it
    (lds.devicelab.noise)."""
    issues = Issues()
    if isinstance(data, dict):
        try:
            size = len(canonical_json(data))
        except ValueError as e:  # NaN, Infinity or a lone surrogate: not a JSON document at all
            raise LdsError("bad_document", f"the document is not standard JSON: {e}", status=400) from e
        if size > MAX_DOC_BYTES:
            issues.add("error", "structure", "too_large", f"the document is larger than {MAX_DOC_BYTES >> 20} MiB")
            return report(issues)
        try:
            doc = DeviceSnapshotDoc.model_validate(data)
        except ValidationError as e:
            for err in e.errors(include_url=False)[:50]:
                where = ".".join(str(x) for x in err["loc"])
                issues.add("error", "structure", "schema", f"{where}: {err['msg']}", parameter=where or None)
            return report(issues)
    else:
        doc = data
    if len(canonical_json(doc.model_dump(mode="json"))) > MAX_DOC_BYTES:
        issues.add("error", "structure", "too_large", f"the document is larger than {MAX_DOC_BYTES >> 20} MiB")
    _structure(doc, issues)
    _logic(doc, issues)
    _performance(doc, issues)
    for surface, why in browser_noise(doc, others).items():
        category, name = PROBES[surface]
        issues.add(
            "warning",
            "logic",
            "browser_noise",
            f"{surface}: {why}",
            f"the {surface} values ({', '.join(SURFACES[surface])}) are the browser's noise, not the device's: LDS "
            "neither applies nor compares them; capture with the browser's protection off for the device's own",
            category,
            f"{category}.{name}",
        )
    return report(issues)


def _structure(doc: DeviceSnapshotDoc, issues: Issues) -> None:
    for o in doc.observations:
        p = f"{o.category}.{o.name}"
        kind = CATALOG.get(o.category, {}).get(o.current_name)
        if o.status in UNAVAILABLE_STATUSES:
            if (o.category, o.name) in NEVER_AVAILABLE:
                continue
            issues.add(
                "warning",
                "structure",
                "value_unavailable",
                f"{p} is {o.status}" + (f": {o.note}" if o.note else ""),
                "the profile cannot reproduce a value the device did not report",
                o.category,
                p,
            )
            continue
        if o.status == "user_declared":
            issues.add(
                "info",
                "structure",
                "user_declared",
                f"{p} was typed by the user and is not confirmed by a measurement",
                category=o.category,
                parameter=p,
            )
        if not well_typed(o.category, o.current_name, o.value):
            matches_kind = (
                kind in _TYPES and isinstance(o.value, _TYPES[kind]) and isinstance(o.value, bool) == (kind == "bool")
            )
            issues.add(
                "error",
                "structure",
                "type",
                f"{p} has invalid fields"
                if not kind or matches_kind
                else f"{p} must be a {kind}, got {type(o.value).__name__}",
                category=o.category,
                parameter=p,
            )
    _ranges(doc, issues)
    consented = set(doc.consent.categories)
    version = tuple(int(x) for x in re.findall(r"\d+", doc.collector_version)[:3])

    def later(cat: str, n: str) -> bool:  # a name of a newer collector than the document's
        return (
            (version < (1, 11) and n in CATALOG_1_11.get(cat, {}))
            or (version < (1, 11, 2) and n in CATALOG_1_11_2.get(cat, {}))
            or (version < (1, 12) and n in CATALOG_1_12.get(cat, {}))
            or (version < (1, 12, 1) and n in CATALOG_1_12_1.get(cat, {}))
            or (version < (1, 13) and n in CATALOG_1_13.get(cat, {}))
            or (version < (1, 13, 3) and n in CATALOG_1_13_3.get(cat, {}))
            or (version < (1, 14) and n in CATALOG_1_14.get(cat, {}))
            or (version < (1, 18) and n in CATALOG_1_18.get(cat, {}))
            or (version < (1, 20) and n in CATALOG_1_20.get(cat, {}))
        )

    for cat, names in CATALOG.items():
        missing = sorted(n for n in names if doc.obs(cat, n) is None and not later(cat, n))
        if missing:
            consent = cat in consented
            issues.add(
                "warning" if consent else "info",
                "structure",
                "not_collected" if consent else "not_consented",
                f"{cat}: not in the document: {', '.join(missing)}",
                "re-capture with a current capture page" if consent else "the user did not consent to this category",
                cat,
            )


def well_typed(category: str, name: str, value: Any) -> bool:
    """The value has its catalog type (names outside the catalog: any)."""
    kind = "dict" if name in DEEP.get(category, ()) else CATALOG.get(category, {}).get(name)
    if kind and kind != "any" and (not isinstance(value, _TYPES[kind]) or isinstance(value, bool) != (kind == "bool")):
        return False
    if kind in ("num", "int"):
        return _num(value) is not None
    if category == "platform" and name == "ua_data":
        high = value.get("high_entropy") or {}
        return isinstance(high, dict) and all(
            isinstance(items, list) and all(isinstance(b, dict) and isinstance(b.get("brand"), str) for b in items)
            for items in (value.get("brands") or [], high.get("fullVersionList") or [])
        )
    if category == "browser" and name == "http_headers":
        headers = value.get("headers", [])
        return isinstance(headers, list) and all(
            isinstance(h, list) and len(h) == 2 and all(isinstance(x, str) for x in h) for h in headers
        )
    if category == "fonts" and name == "faces":
        return all(isinstance(f, dict) and (f.get("sha256") is None or isinstance(f["sha256"], str)) for f in value)
    if category == "capabilities":
        if name == "sensors":
            return all(
                value.get(k) is None or isinstance(value[k], dict) for k in ("motion", "orientation", "absolute")
            )
        if name == "battery" and value.get("level") is not None:
            level = _num(value["level"])
            return level is not None and 0 <= level <= 1
        if name == "connection" and value.get("downlink_max") is not None:
            speed = _num(value["downlink_max"])
            return speed is not None and 0 <= speed <= 1000000
        if name == "webrtc_ice":
            return all(
                isinstance(value.get(k, []), list) and all(isinstance(x, str) for x in value.get(k, []))
                for k in ("host", "protocols", "types")
            )
        if name == "camera_modes":
            return (
                isinstance(value, dict)
                and isinstance(value.get("cameras", []), list)
                and all(_camera(cam) for cam in [value.get("main") or {}, *value.get("cameras", [])])
            )
        if name == "camera_default":
            return _camera(value)
    return True


def _camera(cam: Any) -> bool:
    if not isinstance(cam, dict) or not isinstance(cam.get("ladder") or [], list):
        return False
    caps = cam.get("capabilities") or {}
    return (
        isinstance(caps, dict)
        and all(isinstance(caps.get(k) or {}, dict) for k in ("width", "height", "zoom", "frameRate"))
        and isinstance(caps.get("whiteBalanceMode") or [], list)
        and "default" not in cam
    )


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) and abs(v) <= 1e100 else None


def _ranges(doc: DeviceSnapshotDoc, issues: Issues) -> None:
    def rng(cat: str, name: str, lo: float, hi: float) -> None:
        v = _num(doc.value(cat, name))
        if v is not None and not lo <= v <= hi:
            issues.add(
                "error", "structure", "range", f"{cat}.{name}={v:g} is outside {lo:g}..{hi:g}", "", cat, f"{cat}.{name}"
            )

    def one_of(cat: str, name: str, allowed: tuple[float, ...]) -> None:
        v = _num(doc.value(cat, name))
        if v is not None and v not in allowed:
            shown = ", ".join(f"{a:g}" for a in allowed)
            issues.add(
                "error", "structure", "range", f"{cat}.{name}={v:g} is not one of {shown}", "", cat, f"{cat}.{name}"
            )

    rng("display", "device_pixel_ratio", 0.5, 5)
    one_of("display", "color_depth", COLOR_DEPTHS)
    rng("audio", "sample_rate", 3000, 768000)
    rng("audio", "max_channel_count", 0, 1024)  # 0: a computer without an audio output
    rng("audio", "channel_count", 1, 1024)
    rng("cpu", "logical_processors", 1, 1024)
    rng("cpu", "performance", 0, 4)  # navigator.cpuPerformance: 0 unknown, 1 low ... 4 ultra
    one_of("cpu", "device_memory_gb", DEVICE_MEMORY)
    for name in ("screen_width", "screen_height", "avail_width", "avail_height"):
        rng("display", name, 1, 32768)
    for name in ("inner_width", "inner_height", "outer_width", "outer_height"):
        rng("display", name, 0, 32768)
    for b in doc.benchmarks:
        p = f"benchmark {b.name}"
        if any(i < 0 or i >= len(b.samples) for i in b.outliers):
            issues.add(
                "error",
                "structure",
                "outlier_index",
                f"{p}: outlier indices outside 0..{len(b.samples) - 1}",
                category=b.category,
                parameter=b.name,
            )
            continue
        if any(x > 1e100 for x in b.samples):  # leave room to square deviations and sum a thousand of them
            issues.add("error", "structure", "range", f"{p}: sample too large for statistics", parameter=b.name)
            continue
        stats, out, stab = st.recompute(b)
        if (stats is None) != (b.stats is None) or (
            stats is not None
            and b.stats is not None
            and not all(st.close(getattr(stats, k), getattr(b.stats, k)) for k in type(stats).model_fields)
        ):
            issues.add(
                "error",
                "structure",
                "stats_mismatch",
                f"{p}: the reported statistics differ from the ones recomputed from its samples",
                "the document was edited after capture or the collector is broken; re-capture",
                b.category,
                b.name,
            )
        elif sorted(out) != sorted(b.outliers) or stab != b.stability:
            issues.add(
                "error",
                "structure",
                "stats_mismatch",
                f"{p}: outliers/stability ({b.outliers}, {b.stability}) differ from the recomputed ({out}, {stab})",
                "the document was edited after capture or the collector is broken; re-capture",
                b.category,
                b.name,
            )


def _os_sets(doc: DeviceSnapshotDoc) -> list[tuple[str, set[str]]]:
    out: list[tuple[str, set[str]]] = []
    osf = doc.value("platform", "os_family")
    if isinstance(osf, str) and osf != "unknown":
        out.append((f"os_family={osf}", _OS_ALIASES.get(osf, {osf})))
    ua = doc.value("platform", "user_agent")
    if isinstance(ua, str):
        found = next((oses for token, oses in _UA_OS if token in ua), None)
        if found:
            out.append((f"the User-Agent ({'/'.join(sorted(found))})", found))
    nav = doc.value("platform", "navigator_platform")
    if isinstance(nav, str) and nav:
        nav_oses = (
            {"windows"}
            if nav.startswith("Win")
            else {"macos", "ipados"}
            if nav.startswith("Mac")
            else {"ipados", "ios"}
            if nav == "iPad"
            else {"ios"}
            if nav in ("iPhone", "iPod")
            else {"linux", "android", "chromeos"}
            if nav.startswith("Linux")
            else None
        )
        if nav_oses:
            out.append((f"navigator.platform={nav!r}", nav_oses))
    hint = doc.device.platform
    if hint != "other":
        out.append((f"the device's platform {hint}", _OS_ALIASES.get(hint, {hint})))
    return out


def _logic(doc: DeviceSnapshotDoc, issues: Issues) -> None:
    v = doc.value
    sets = _os_sets(doc)
    if sets and not set.intersection(*(s for _, s in sets)):
        issues.add(
            "error",
            "logic",
            "os_contradiction",
            "the platform sources disagree: " + "; ".join(label for label, _ in sets),
            "a desktop-mode or spoofed User-Agent, or a device registered under the wrong platform; re-capture or "
            "fix the device's platform",
            "platform",
            "platform.os_family",
        )
    osn = os_name(doc)
    fam, eng = v("browser", "family"), v("browser", "engine")
    if isinstance(eng, str):
        expected = (
            "webkit"
            if osn == "ios" or fam == "safari"
            else "blink"
            if fam in ("chrome", "edge", "opera", "samsung")
            else "gecko"
            if fam == "firefox"
            else None
        )
        if expected and eng != expected:
            why = "every iOS browser uses WebKit" if osn == "ios" else f"{fam} uses {expected}"
            issues.add(
                "error",
                "logic",
                "engine_mismatch",
                f"browser.engine={eng} contradicts browser.family={fam} ({why})",
                category="browser",
                parameter="browser.engine",
            )
    # Reported, never hidden or rewritten: the captured browser was headless or automated.
    ua = v("platform", "user_agent")
    if isinstance(ua, str) and "HeadlessChrome" in ua:
        issues.add(
            "info",
            "logic",
            "headless_browser",
            "the User-Agent contains HeadlessChrome: the captured browser was headless Chromium, and a page sees "
            "that; a profile built from this snapshot presents the same string",
            category="platform",
            parameter="platform.user_agent",
        )
    if v("browser", "webdriver") is True:
        issues.add(
            "info",
            "logic",
            "automation_controlled",
            "navigator.webdriver was true: the captured browser was controlled by automation (WebDriver or DevTools)",
            category="browser",
            parameter="browser.webdriver",
        )
    touch, points = v("browser", "touch"), v("browser", "max_touch_points")
    if v("platform", "mobile") is True and (touch is False or points == 0):
        issues.add(
            "warning",
            "logic",
            "mobile_without_touch",
            "a mobile device reports no touch support",
            category="browser",
            parameter="browser.touch",
        )
    # iPadOS WebKit can give the full available area in the other orientation.
    rotated = (
        v("platform", "os_family") == "ipados"
        and eng == "webkit"
        and (v("display", "avail_width"), v("display", "avail_height"))
        == (v("display", "screen_height"), v("display", "screen_width"))
    )
    for dim in ("width", "height"):
        screen, avail, inner = (_num(v("display", f"{k}_{dim}")) for k in ("screen", "avail", "inner"))
        if screen and avail and avail > screen and not rotated:
            issues.add(
                "error",
                "logic",
                "avail_exceeds_screen",
                f"avail_{dim} {avail:g} > screen_{dim} {screen:g}: the usable area cannot exceed the screen",
                category="display",
                parameter=f"display.avail_{dim}",
            )
        if screen and inner and inner > screen:
            issues.add(
                "warning",
                "logic",
                "viewport_exceeds_screen",
                f"inner_{dim} {inner:g} > screen_{dim} {screen:g}",
                "page zoom below 100% during the capture",
                "display",
                f"display.inner_{dim}",
            )
    dpr = _num(v("display", "device_pixel_ratio"))
    if dpr and osn and TYPICAL_DPR.get(osn) and dpr not in TYPICAL_DPR[osn]:
        issues.add(
            "warning",
            "logic",
            "dpr_unusual",
            f"devicePixelRatio {dpr:g} is not a {osn} display scale",
            "browser zoom changes devicePixelRatio; capture at 100% zoom",
            "display",
            "display.device_pixel_ratio",
        )
    _webgl(doc, osn, issues)
    rate = _num(v("audio", "sample_rate"))
    rates = v("audio", "offline_rates")
    if rate and rate not in COMMON_RATES and not (isinstance(rates, list) and rate in rates):
        issues.add(
            "warning",
            "logic",
            "sample_rate_unusual",
            f"audio.sample_rate {rate:g} Hz is not a usual output rate",
            category="audio",
            parameter="audio.sample_rate",
        )
    if v("fonts", "complete") is True and v("fonts", "method") != "local_font_access":
        issues.add(
            "error",
            "logic",
            "fonts_complete",
            "fonts.complete is true only with Local Font Access; a probe finds only the candidates it tries",
            category="fonts",
            parameter="fonts.complete",
        )
    model = doc.obs("cpu", "model")
    if model is not None and model.status == "available":
        issues.add(
            "error",
            "logic",
            "cpu_model_available",
            "cpu.model cannot be read by a browser, so it cannot be 'available'",
            "store it as user_declared if the user typed it",
            "cpu",
            "cpu.model",
        )


def _webgl(doc: DeviceSnapshotDoc, osn: str | None, issues: Issues) -> None:
    v = doc.value
    for p, es in (("webgl", 0), ("webgl2", 1)):
        avail, ver = v("gpu", f"{p}.available"), v("gpu", f"{p}.version")
        if (avail is True and not ver) or (avail is False and ver):
            issues.add(
                "error",
                "logic",
                "webgl_version",
                f"gpu.{p}.available={avail} but gpu.{p}.version={ver!r}",
                category="gpu",
                parameter=f"gpu.{p}.available",
            )
        limits = v("gpu", f"{p}.limits")
        for name, value in (limits or {}).items() if isinstance(limits, dict) else ():
            mins = WEBGL_LIMITS.get(name)  # what every OpenGL ES 2.0 (WebGL1) / 3.0 (WebGL2) implementation reports
            floor = mins[es] if mins and name != "MIN_PROGRAM_TEXEL_OFFSET" else None
            values = [x for x in (value if isinstance(value, list) else [value]) if _num(x) is not None]
            if floor is not None and any(x < floor for x in values):
                gl = "OpenGL ES 3.0 (WebGL2)" if es else "OpenGL ES 2.0 (WebGL1)"
                issues.add(
                    "error",
                    "logic",
                    "limit_below_minimum",
                    f"gpu.{p}.limits.{name}={value} is below the {gl} minimum {floor}",
                    "no conforming implementation reports it; the document was edited",
                    "gpu",
                    f"gpu.{p}.limits.{name}",
                )
            if name in POW2_LIMITS and isinstance(value, int) and value > 0 and value & (value - 1):
                issues.add(
                    "warning",
                    "logic",
                    "limit_not_pow2",
                    f"gpu.{p}.limits.{name}={value} is not a power of two",
                    category="gpu",
                    parameter=f"gpu.{p}.limits.{name}",
                )
        exts = v("gpu", f"{p}.extensions")
        bad = (
            [str(x) for x in exts if not isinstance(x, str) or not _EXT_NAME.match(x)] if isinstance(exts, list) else []
        )
        if bad:
            issues.add(
                "error",
                "logic",
                "extension_name",
                f"gpu.{p}.extensions has invalid names: {', '.join(bad[:5])}",
                "extension names are letters, digits and _",
                "gpu",
                f"gpu.{p}.extensions",
            )
    renderer = v("gpu", "webgl.unmasked_renderer") or v("gpu", "webgl.renderer")
    if isinstance(renderer, str) and osn:
        wrong = (
            (("Direct3D" in renderer or "D3D11" in renderer) and osn != "windows")
            or ("Apple" in renderer and osn == "windows")
            or ("Metal" in renderer and osn not in ("macos", "ios"))
        )
        if wrong:
            issues.add(
                "error",
                "logic",
                "renderer_os_mismatch",
                f"WebGL renderer {renderer!r} cannot occur on {osn}",
                category="gpu",
                parameter="gpu.webgl.unmasked_renderer",
            )
        if any(s in renderer for s in ("SwiftShader", "llvmpipe")):
            issues.add(
                "warning",
                "logic",
                "software_renderer",
                f"{renderer!r} is a software renderer: the browser had no GPU acceleration",
                "check hardware acceleration in the browser settings",
                "gpu",
                "gpu.webgl.unmasked_renderer",
            )
    if v("gpu", "webgpu.adapter") and v("gpu", "webgpu.available") is not True:
        issues.add(
            "error",
            "logic",
            "webgpu_adapter",
            "gpu.webgpu.adapter is present but gpu.webgpu.available is not true",
            category="gpu",
            parameter="gpu.webgpu.available",
        )


def _performance(doc: DeviceSnapshotDoc, issues: Issues) -> None:
    for b in doc.benchmarks:
        if b.correct is False or b.error:
            issues.add(
                "warning",
                "performance",
                "benchmark_failed",
                f"{b.name} failed: {b.error or 'the correctness check failed'} ({b.check})",
                "its timing is not used",
                b.category,
                b.name,
            )
        elif b.stability == "unstable":
            cv = f"cv {b.stats.cv:.2f}" if b.stats else ""
            issues.add(
                "warning",
                "performance",
                "benchmark_unstable",
                f"{b.name} is unstable ({cv}, {len(b.outliers)} outliers)",
                "close other apps and re-run the benchmarks",
                b.category,
                b.name,
            )
        elif b.stability == "skipped":
            issues.add("info", "performance", "benchmark_skipped", f"{b.name} was skipped", "", b.category, b.name)
    if doc.consent.benchmarks:
        names = {b.name for b in doc.benchmarks}
        missing = [n for n in SUITE_V1 if n not in names]
        if missing:
            issues.add("warning", "performance", "benchmarks_missing", f"not measured: {', '.join(missing)}")
    elif not doc.benchmarks:
        issues.add("info", "performance", "no_benchmarks", "benchmarks were not run")
    c = doc.conditions
    if c.visibility == "hidden":
        issues.add(
            "warning",
            "performance",
            "page_hidden",
            "the page was hidden while measuring: browsers throttle background tabs",
            "keep the capture page in front",
        )
    if (c.battery or {}).get("charging") is False:
        issues.add(
            "warning",
            "performance",
            "on_battery",
            "the device ran on battery: the OS may have throttled the CPU",
            "connect the charger and re-run",
        )


def validate_profile(
    profile: LabProfileCreate,
    snapshots: dict[str, DeviceSnapshotDoc],
    host: HostInfo,
    snapshot_status: dict[str, str] | None = None,
    noised: dict[str, dict[str, str]] | None = None,
) -> ValidationReport:
    """Profile status: INVALID on errors, UNSUPPORTED when an enabled adapter can apply nothing here,
    PARTIALLY_VALID when some requested parameters cannot be applied."""
    from lds.devicelab.resolve import resolve

    r = resolve(profile, snapshots, host, noised)
    issues = Issues(r.issues)
    for sid in sorted(set(r.sources.values())):
        if (snapshot_status or {}).get(sid) == "INVALID":
            issues.add(
                "error",
                "logic",
                "source_invalid",
                f"snapshot {sid} is INVALID",
                "fix or re-capture the snapshot, or choose another one",
            )
    for row in r.rows:
        if row.plan == "UNSUPPORTED":
            issues.add(
                "warning",
                "apply",
                "unsupported",
                f"{row.adapter}: {row.parameter}: {row.reason}",
                row.alternative,
                row.adapter,
                row.parameter,
            )
    status: ValidationStatus | None = None
    if not any(i.severity == "error" for i in issues):
        for adapter, on in profile.enabled_adapters.model_dump().items():
            plans = {row.plan for row in r.rows if row.adapter == adapter}
            if on and "UNSUPPORTED" in plans and "APPLY" not in plans:
                status = "UNSUPPORTED"
    return report(issues, status, PROFILE_VALIDATOR_VERSION)
