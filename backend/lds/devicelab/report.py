"""Session verification report: the resolver's rows against what the capture page observed inside the
session. APPLIED only when the observation equals the request; anything else is MISMATCH with the observed value.
UNSUPPORTED rows stay UNSUPPORTED and show what the host itself has (e.g. its real GPU renderer). Throttling is
measured and judged against its tolerance with the actual error. The session's WebGL probe (sessions.WEBGL_PROBE)
adds a verification render row and holds WebGL2-off and MAX_TEXTURE_SIZE to what pages can actually do with them."""

from __future__ import annotations

import re
from collections import Counter
from statistics import median
from typing import Any

from lds.devicelab.calibrate import relative_error
from lds.devicelab.resolve import (
    APPLIED_REASON,
    COMPARED,
    COMPARED_REASON,
    COMPARED_VIEW,
    FORM_VERSION,
    GPU_CANVAS,
    MASKED,
    MATH_SLACK,
    ON_DEVICE,
    OWN,
    TLS_HELLO_SWITCHED,
    TLS_TAI,
    TRUST_ANCHOR_IDS,
    answers_view,
    battery_view,
    camera_answers,
    camera_default_view,
    camera_modes,
    camera_photos,
    facing_view,
    media_caps_view,
    media_types_view,
    microphone_view,
    sensor_shape,
    voices_view,
    webauthn_view,
)
from lds.devicelab.schemas import CATEGORIES, DeviceSnapshotDoc, ExpectedRow, ReportResult, ReportRow
from lds.devicelab.validator import DEEP
from lds.diagnostics.service import ICU_LEGACY, _fonts_match
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig, expand_version
from lds.services import accuracy, apple_names

LIMIT = "gpu.webgl.limits."
WEBGPU_LIMIT = "gpu.webgpu.limits."
THROTTLE = "cpu_throttling_rate"
GPU_THROTTLE = "throttling.gpu"
CH_KEYS = ("architecture", "bitness", "model", "os_version")
SOFTWARE = ("SwiftShader", "software")  # the capture page's backend for a software renderer
# the capture page's backendOf (capture/src/core/collect/gpu.ts) for an ANGLE renderer string
ANGLE_BACKENDS = ((r"Direct3D11|D3D11", "ANGLE Direct3D11"), (r"Direct3D9|D3D9", "ANGLE Direct3D9"),
                  (r"Metal", "ANGLE Metal"), (r"Vulkan", "ANGLE Vulkan"), (r"OpenGL", "ANGLE OpenGL"))  # fmt: skip


def backend_of(renderer: str) -> str:
    """What the capture page's backend probe derives from a renderer string."""
    if re.search(r"SwiftShader|llvmpipe|softpipe|Software", renderer, re.I):
        return "SwiftShader" if re.search(r"SwiftShader", renderer, re.I) else "software"
    if "ANGLE" in renderer:
        return next((name for pat, name in ANGLE_BACKENDS if re.search(pat, renderer, re.I)), "ANGLE")
    return "WebKit" if re.search(r"WebKit|^Apple GPU$", renderer) else "native"


INVALID_VALUE = 0x0501
RENDER = [255, 128, 64, 255]  # the probe's gpu.webgl_fill pixel
RENDER_REASON = "verification render: a gpu.webgl_fill draw into a 256x256 framebuffer, read back with readPixels"


def _limit_values(doc: DeviceSnapshotDoc, name: str) -> list[Any]:
    """Every value the page saw for one limit, over both contexts ([w, h] pairs give both)."""
    out: list[Any] = []
    for ctx in ("webgl", "webgl2"):
        limits = doc.value("gpu", f"{ctx}.limits")
        v = limits.get(name) if isinstance(limits, dict) else None
        out += v if isinstance(v, list) else [] if v is None else [v]
    return out


CAMERA_LABELLED = ("capabilities.camera_modes", "capabilities.camera_photo")


def session_labels(row: ExpectedRow, env: BrowserEnvironmentConfig) -> ExpectedRow:
    """A Mac identity's session names the device's cameras in its own language, as the runtime does (apple_names:
    "Камера MacBook Air" captured in Russian is "MacBook Air-Kamera" behind a German exit): the requested labels of
    the camera rows as that session shows them, so a language does not count as another camera (round 12)."""
    ch = env.client_hints.platform if env.client_hints else None
    if row.parameter not in CAMERA_LABELLED or not isinstance(row.requested, dict):
        return row
    if ch != "macOS" and env.platform != "MacIntel":
        return row
    language = env.locale or env.languages[0]
    named = {apple_names.device_name(k, language, "macos"): v for k, v in row.requested.items()}
    return row.model_copy(update={"requested": named}) if named != row.requested else row


def observed(doc: DeviceSnapshotDoc, row: ExpectedRow) -> Any:
    """The session's own value for a row's parameter (None: the page did not observe it)."""
    seen = _observed(doc, row)
    # an empty dict is a value (Android's empty keyboard layout map), keys without values are not
    return None if isinstance(seen, dict) and seen and all(x is None for x in seen.values()) else seen


def _measured(seen: dict[str, Any], want: Any) -> set[str]:
    """The session's cameras a camera row compares: those the device measured (an iPhone 18 Pro Max run lists 8
    cameras and measured 6), unless the session has none of them (then all of its own show the difference)."""
    return (want.keys() & seen.keys() if isinstance(want, dict) else set()) or set(seen)


def _observed(doc: DeviceSnapshotDoc, row: ExpectedRow) -> Any:
    v, p = doc.value, row.parameter
    if row.requested == MASKED:  # masked: WebGL works and no unmasked value is obtainable
        o = doc.obs("gpu", p.removeprefix("gpu."))
        hidden = v("gpu", "webgl.available") is True and o is not None and o.status == "unavailable"
        return MASKED if hidden else v("gpu", p.removeprefix("gpu."))
    if p == "fingerprint.noise":  # a page cannot tell noise from the device's own output: the hash is shown
        return {"audio.offline_render_hash": v("audio", "offline_render_hash")}
    if p == "network.webrtc_ice":  # a Chromium session's: the capture page's own ICE probe in it
        return v("capabilities", "webrtc_ice")
    if p == TLS_TAI:  # the session's own ClientHello through the network echo
        hello = v("browser", "tls_hello")
        exts = hello.get("extensions") if isinstance(hello, dict) else None
        return TRUST_ANCHOR_IDS in exts if isinstance(exts, list) else None
    if p in ("display.screen", "display.viewport"):
        prefix = "screen" if p == "display.screen" else "inner"
        return {"width": v("display", f"{prefix}_width"), "height": v("display", f"{prefix}_height")}
    if p == "display.avail":  # the available area, and the window (outer size at screenX/screenY)
        return {"x": v("display", "avail_left"), "y": v("display", "avail_top"),
                "width": v("display", "avail_width"), "height": v("display", "avail_height")}  # fmt: skip
    if p == "display.outer":
        return {"x": v("display", "screen_x"), "y": v("display", "screen_y"),
                "width": v("display", "outer_width"), "height": v("display", "outer_height")}  # fmt: skip
    if p in ("capabilities.apis.platform", "capabilities.answers"):  # the keys the plan decides
        seen = v("capabilities", "apis") if p.endswith("platform") else answers_view(v("capabilities", "answers"))
        keys = row.requested if isinstance(row.requested, dict) else {}
        return {k: seen.get(k) for k in keys} if isinstance(seen, dict) else None
    # what a page can tell of the sensors, battery, cameras, voices and WebAuthn answers
    surfaces = {"capabilities.sensors": sensor_shape, "capabilities.battery": battery_view,
                "capabilities.speech_voices": voices_view, "capabilities.webauthn": webauthn_view}  # fmt: skip
    if p in surfaces:
        return surfaces[p](v("capabilities", p.removeprefix("capabilities.")))
    if p == "capabilities.permissions" and isinstance(row.requested, dict):  # the states the plan decides
        seen = v("capabilities", "permissions")
        return {k: seen.get(k) for k in row.requested} if isinstance(seen, dict) else None
    if p == "browser.do_not_track":  # whether the page's navigator.doNotTrack is "1"
        extras = v("browser", "navigator_extras")
        return extras.get("do_not_track") == "1" if isinstance(extras, dict) and "do_not_track" in extras else None
    if p == "capabilities.connection":
        c = v("capabilities", "connection")
        return {"type": c.get("type"), "downlink_max": c.get("downlink_max")} if isinstance(c, dict) else None
    if p == "capabilities.media_devices":
        return facing_view(v("capabilities", "media_devices"))
    # the session's own camera modes, default, ImageCapture state and MIME answers, read as the device's were
    if p == "capabilities.camera_modes":
        cams = v("capabilities", "camera_modes")
        got = camera_modes(cams, v("platform", "os_family"), v("capabilities", "camera_default"))
        seen = {k: m["modes"] for k, m in got.items() if k in _measured(got, row.requested)}
        # a device capture without page 7 (collector 1.11 runs) has no default open's mode: the session's is not
        # compared either (camera_answers compares the default open where the device has one)
        bare = {k: m["modes"] for k, m in camera_modes(cams, v("platform", "os_family")).items() if k in seen}
        return (bare if seen != row.requested and bare == row.requested else seen) or None
    if p == "capabilities.camera_default":
        return camera_default_view(v("capabilities", "camera_default"))
    if p == "capabilities.camera_answers":  # a default open the device's capture has not is not compared
        answers = camera_answers(v("capabilities", "camera_modes"), v("capabilities", "camera_default"))
        no_default = isinstance(row.requested, dict) and row.requested.get("default") is None
        return {**answers, "default": None} if answers and no_default else answers
    if p == "capabilities.camera_photo":  # a part the device's capture has not (no page 7: no "photo") is not compared
        seen = camera_photos(v("capabilities", "camera_modes"), v("capabilities", "camera_default"))
        want = row.requested if isinstance(row.requested, dict) else {}
        return {k: {n: x for n, x in s.items() if n != "photo" or "photo" in _dict(want.get(k))}
                for k, s in seen.items() if k in _measured(seen, want)} or None  # fmt: skip
    if p == "capabilities.media_type_answers":
        return media_types_view(v("capabilities", "media_type_answers"))
    if p == "capabilities.microphone_modes":
        return microphone_view(v("capabilities", "microphone_modes"))
    if p == "capabilities.media_caps":  # MediaCapabilities and WebCodecs hardware answers per codec
        return media_caps_view(v("capabilities", "media_caps"))
    if p in ("capabilities.video_codecs", "capabilities.audio_codecs") and isinstance(row.requested, dict):
        seen = v("capabilities", p.removeprefix("capabilities."))  # the types the device's capture asked about
        return {t: seen.get(t) for t in row.requested} if isinstance(seen, dict) else None
    if p == "capabilities.system_colors" and isinstance(row.requested, dict):  # the keywords the plan sets
        seen = v("capabilities", "system_colors")
        if not isinstance(seen, dict):
            return None
        return {s: {k: _dict(seen.get(s)).get(k) for k in _dict(want)} for s, want in row.requested.items()}
    if p == "fonts.system_font_sizes" and isinstance(row.requested, dict):  # the keywords the plan sets (patch 0033)
        seen = v("fonts", "system_keywords")
        return {k: seen.get(k) for k in row.requested} if isinstance(seen, dict) else None
    if p == "client_hints":  # what the page reads back of the hints LDS sets
        seen = {k: v("platform", k) for k in CH_KEYS}
        return {**seen, "platform": v("platform", "os_family"), "mobile": v("platform", "mobile")}
    if p.endswith(".extensions.missing_on_host"):  # UNSUPPORTED: what the host has instead
        return v("gpu", p.removeprefix("gpu.").removesuffix(".missing_on_host"))
    if p == "fonts.missing":
        return v("fonts", "families")
    if p in ("gpu.webgl.limits", f"{LIMIT}other"):
        names = row.source if isinstance(row.source, dict) else {}
        return {n: observed(doc, row.model_copy(update={"parameter": LIMIT + n})) for n in names}
    if p.startswith(LIMIT):
        readings = _limit_values(doc, p.removeprefix(LIMIT))
        if any(type(x) not in (float, int) for x in readings):
            return None
        values = sorted(set(readings))
        return values[0] if len(values) == 1 else values or None
    if p == "gpu.backend" and v("gpu", "webgl.available") is False and v("gpu", "webgl2.available") is not True:
        return "disabled"
    if p == "gpu.webgpu":
        return v("gpu", "webgpu.available")
    if p == "gpu.webgpu.adapter":
        return v("gpu", "webgpu.adapter")
    if p in ("gpu.webgl.power_preference", "gpu.webgpu.adapters"):  # collector 1.14.0: the strings per preference
        seen = _dict(v("gpu", p.removeprefix("gpu.")))
        seen = _dict(seen.get("webgl")) if p == "gpu.webgl.power_preference" else seen
        want = _dict(row.requested)
        return {k: {n: e.get(n) for n in _dict(want.get(k))} if isinstance(e, dict) else None
                for k, e in seen.items() if k in want} or None  # fmt: skip
    if p.startswith(WEBGPU_LIMIT):
        limits = v("gpu", "webgpu.limits")
        return limits.get(p.removeprefix(WEBGPU_LIMIT)) if isinstance(limits, dict) else None
    if p.startswith("gpu.webgpu.features."):  # UNSUPPORTED: the features the session's adapter has instead
        return v("gpu", "webgpu.features")
    if p == "gpu.webgpu.subgroup_sizes":
        a = v("gpu", "webgpu.adapter")
        return [a.get("subgroup_min_size"), a.get("subgroup_max_size")] if isinstance(a, dict) else None
    if p == "audio.output":
        return {"sample_rate": v("audio", "sample_rate"), "channels": v("audio", "max_channel_count")}
    category, _, name = p.partition(".")
    value = v(category, name) if category in CATEGORIES and name else None
    return COMPARED_VIEW[p](value) if p in COMPARED_VIEW else value


def _key(name: Any) -> str:
    return "".join(str(name).split()).casefold()  # fontconfig compares family names ignoring case and blanks


def _casefold(name: Any) -> str:
    return str(name).casefold()


def _same(
    row: ExpectedRow,
    seen: Any,
    doc: DeviceSnapshotDoc,
    env: BrowserEnvironmentConfig,
    version: str,
    fontconfig: list[list[str]] | None,
) -> bool:
    p = row.parameter
    req: Any = row.requested
    if seen is None or isinstance(seen, bool) != isinstance(req, bool):
        return False
    if p == "fonts.families" and env.fonts is not None and env.fonts.android and isinstance(seen, list):
        # Android's fonts.xml names (and the full names local() finds): what the device's own capture saw
        return isinstance(row.source, list) and {_key(x) for x in seen} == {_key(x) for x in row.source}
    if p == "fonts.families" and env.fonts is not None and isinstance(seen, list) and isinstance(req, list):
        # a family of the device's own the set left out that this host draws anyway is the device's, no mismatch (on
        # Windows: Arial Narrow, which Chrome there finds too, absent from its fontconfig); keep original spacing on
        # Mac and Windows so "YuGothic" does not pass for an unrequested "Yu Gothic"
        fk = _casefold if emulation.font_platform(env) in ("mac", "win") else _key
        extra = {fk(x) for x in row.source} - {fk(x) for x in req} if isinstance(row.source, list) else set()
        seen = [x for x in seen if fk(x) not in extra]
        # A hidden substitute is in fc-list for rendering, but must not match a page's request by its own name.
        hidden = {_key(t) for t in env.fonts.aliases.values()} - {_key(n) for n in env.fonts.families}
        if any(_key(x) in hidden for x in seen):
            return False
        # a width probe only finds names it tries: those it saw and the requested ones
        probe = {"method": doc.value("fonts", "method"), "candidates": [*seen, *req]}
        return _fonts_match(env, {"fonts": probe, "fontconfig": fontconfig})(seen, None) is True
    if p == "browser.timezone" and isinstance(seen, str) and isinstance(req, str):
        return ICU_LEGACY.get(seen, seen) == ICU_LEGACY.get(req, req)  # ICU reports some zones by a legacy name
    if p == "platform.user_agent" and isinstance(req, str):
        return bool(seen == expand_version(req, version))
    if p == "client_hints" and isinstance(req, dict) and isinstance(seen, dict):
        want = {k: req.get(k) for k in ("architecture", "bitness", "model", "mobile")}
        want["os_version"] = expand_version(str(req.get("platform_version", "")), version)
        want["platform"] = str(req.get("platform", "")).lower().replace(" ", "")  # "Chrome OS" is os_family chromeos
        if {**seen, **{k: seen[k] or "" for k in CH_KEYS}} != want:
            return False
        if doc.obs("platform", "ua_data") is None:  # collectors before 1.11
            return True
        raw = _dict(doc.value("platform", "ua_data"))
        high = _dict(raw.get("high_entropy"))
        if raw.get("platform") != req.get("platform") or raw.get("mobile") is not req.get("mobile"):
            return False
        if "wow64" in req and high.get("wow64") is not req["wow64"]:
            return False
        brands = raw.get("brands")
        if not isinstance(brands, list) or (
            req.get("brand") and not any(_dict(b).get("brand") == req["brand"] for b in brands)
        ):
            return False
        for key, actual in (("brands", raw.get("brands")), ("full_version_list", high.get("fullVersionList"))):
            if req.get(key) is not None:
                expected = [{**b, "version": expand_version(b["version"], version)} for b in req[key]]
                if actual != expected:
                    return False
        return req.get("full_version") is None or bool(high.get("uaFullVersion") == req["full_version"])
    if p == "gpu.webgpu.adapter" and isinstance(req, dict) and isinstance(seen, dict):
        return all(seen.get(k) == x for k, x in req.items())  # the reported strings (and is_fallback when requested)
    if p == "render.canvas_cpu" and isinstance(req, dict) and isinstance(seen, dict):
        return all(seen.get(k) == x for k, x in req.items())  # under profile noise: the getImageData readback only
    if p == "display.viewport_units" and isinstance(req, dict) and isinstance(seen, dict):  # layout px, rounded
        return all(isinstance(seen.get(k), int | float) and abs(seen[k] - x) <= 1 for k, x in req.items())
    if p == "browser.tap" and isinstance(req, dict) and isinstance(seen, dict):  # floats of one press
        near = {"width": 0.5, "height": 0.5, "pressure": 0.01}
        return all(
            abs(seen[k] - x) <= near[k] + 1e-12
            if k in near and isinstance(seen.get(k), int | float)
            else seen.get(k) == x
            for k, x in req.items()
        )
    if p == "capabilities.battery" and isinstance(req, dict) and isinstance(seen, dict):  # a percent may pass
        return (
            all(seen.get(k) == req[k] for k in req if k != "level")
            and abs(round(seen["level"] * 100) - round(req["level"] * 100)) <= 2
        )
    if (
        p == "capabilities.webauthn" and isinstance(req, dict) and isinstance(seen, dict)
    ):  # the computed ones: Chromium's
        return all(seen.get(k) == x for k, x in req.items() if k != "capabilities" or x is not None)
    if p == "capabilities.speech_voices":  # in the device's order: the first is the default
        return bool(seen == req)
    if p == "capabilities.js_heap" and isinstance(seen, int | float) and isinstance(req, int | float):
        return abs(seen - req) <= req / 10  # V8's limit for the device's memory, bucketed by Chrome
    if p == "capabilities.barcode_formats":  # in the device's order
        return bool(seen == req)
    if p == "audio.output_latency" and isinstance(seen, int | float) and isinstance(req, int | float):
        return abs(seen - req) <= 0.0081  # Chrome rounds it to 8 ms steps (outputLatency quantizing): one step
    if p == "display.refresh_rate_hz" and isinstance(seen, int | float) and isinstance(req, int):
        return abs(seen - req) <= max(2, req / 20)  # measured from requestAnimationFrame intervals: never exact
    per_key = ("gpu.webgl.precision", "gpu.webgl2.samples", "gpu.webgl2.msaa_levels", "gpu.webgl.translated_shader",
               "gpu.webgl.dither", "gpu.webgl.filtering", "gpu.extra_parameters")  # fmt: skip
    if p == "gpu.extra_parameters" and isinstance(req, dict) and isinstance(seen, dict):
        formats = _dict(seen.get("renderable"))
        return all(formats.get(k) == v for k, v in _dict(req.get("renderable")).items()) and all(
            seen.get(k) == v for k, v in req.items() if k != "renderable"
        )
    if p in per_key and isinstance(req, dict) and isinstance(seen, dict):
        return all(seen.get(k) == x for k, x in req.items())  # the formats (sample counts, language, traits) applied
    if p == "gpu.webgl.math" and isinstance(req, dict) and isinstance(seen, dict):
        # each function's log2 largest error within a factor 8 of the device's: the class, not its values
        return all(isinstance(seen.get(k), int | float) and abs(seen[k] - x) <= MATH_SLACK for k, x in req.items())
    if p == "capabilities.media_decoding" and isinstance(req, dict) and isinstance(seen, dict):
        return all(_dict(seen.get(k)).get("power_efficient") is x for k, x in req.items())
    if p == "gpu.backend":
        webgl = doc.value("gpu", "webgl.available")
        ident = env.webgl_identity
        # what the page reads: the device's strings, or masked the bucket's (the launch applies them, gpu.resolve)
        masked = ident is not None and ident.mode == "masked"
        reported = doc.value("gpu", "webgl.unmasked_renderer") if masked else ident and ident.unmasked_renderer
        if isinstance(reported, str) and seen == backend_of(reported):
            return webgl is True and req != "disabled"  # the probe reads the reported renderer, not the one drawing
        gpu = webgl is True and seen not in SOFTWARE
        return bool(
            {"disabled": seen == "disabled" and webgl is False, "swiftshader": seen == "SwiftShader", "gpu": gpu}.get(
                str(req)
            )
        )
    if (
        isinstance(req, list)
        and isinstance(seen, list)
        and p not in ("browser.languages", "display.screens", "gpu.webgpu.subgroup_sizes")
    ):
        return all(_in(x, req) for x in seen) and all(_in(x, seen) for x in req)  # as sets
    return bool(seen == req)


def _in(x: Any, xs: list[Any]) -> bool:
    """x is one of xs by value (a page's dpr 1 is the plan's 1.0, in a dict too) or by its text."""
    return any(x == y or str(x) == str(y) for y in xs)


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _probe_check(row: ExpectedRow, probe: dict[str, Any]) -> tuple[bool, str] | None:
    """The WebGL probe against an applied restriction: (pages cannot get around it, what the probe saw); None when
    the row has no probe check."""
    if row.parameter == "gpu.webgl2.available" and row.requested is False:
        seen = _dict(probe.get("webgl2"))
        on = [k for k in ("canvas", "offscreen", "worker") if seen.get(k) is not False]
        held, what = not on, f"WebGL2 is available in: {', '.join(on)}"
        if held:
            what = "no WebGL2 context in a canvas, an OffscreenCanvas or a worker"
    elif row.parameter == f"{LIMIT}MAX_TEXTURE_SIZE" and isinstance(row.requested, int):
        n, tex = row.requested, _dict(probe.get("texture"))
        want = {"max": n, "at": 0, "above": INVALID_VALUE}
        held = {"canvas", "worker"} <= set(tex) and all(t == want for t in tex.values())
        what = f"texImage2D {n} wide succeeds and {n + 1} fails with INVALID_VALUE (canvas and worker)"
        if not held:
            what = f"texImage2D at the limit and one above it gave {tex}, expected {want} in canvas and worker"
    else:
        return None
    if probe.get("error"):
        return False, f"the in-page WebGL probe failed: {probe['error']}"
    if not held and probe.get("worker_error"):
        what += f" ({probe['worker_error']})"
    return held, what


def render_row(probe: dict[str, Any]) -> ReportRow:
    r = _dict(probe.get("render"))
    px = r.get("pixel")
    ok = (
        not probe.get("error")
        and not r.get("error")
        and isinstance(px, list)
        and len(px) == 4
        and r.get("gl_error") == 0
        and all(isinstance(v, int) and abs(v - w) <= 3 for v, w in zip(px, RENDER, strict=True))
    )
    why = probe.get("error") or r.get("error") or f"drawn {px}, GL error {r.get('gl_error')}"
    return ReportRow(
        adapter="webgl",
        parameter="gpu.webgl.render_check",
        requested=RENDER,
        observed=px,
        result="APPLIED" if ok else "MISMATCH",
        reason=RENDER_REASON if ok else f"{RENDER_REASON}: {why}",
    )


def throttle_row(row: ExpectedRow, perf: dict[str, Any] | None) -> ReportRow:
    """perf: {mode, rate (live), tolerance, base (medians at rate 1), measured (at `rate`), target (relative),
    calibration}. `requested` stays the profile's; the live rate is in `observed`."""
    out = ReportRow(
        **row.model_dump(exclude={"plan"}), result="NOT_REQUESTED" if row.plan == "NOT_REQUESTED" else "INFO"
    )
    if row.plan == "UNSUPPORTED":
        return out.model_copy(update={"result": "UNSUPPORTED"})
    if row.plan != "APPLY":
        return out
    bench = "GPU benchmarks" if row.parameter == GPU_THROTTLE else "control set"
    unmeasured = out.model_copy(update={"result": "MISMATCH", "reason": f"the throttled {bench} was not measured"})
    if perf is None:
        return unmeasured
    rate, tol = float(perf["rate"]), float(perf["tolerance"])
    cal = perf.get("calibration") or {}
    if perf["mode"] == "relative" and cal.get("status") == "unsupported":
        return out.model_copy(
            update={
                "observed": {"rate": rate, "error": cal.get("error")},
                "result": "UNSUPPORTED",
                "reason": "the target is not slower than this host; LDS cannot accelerate",
                "alternative": ON_DEVICE,
            }
        )
    base, measured = perf["base"], perf["measured"]
    if perf["mode"] == "manual":
        want = float(row.requested) if isinstance(row.requested, int | float) else rate
        ratios = {n: measured[n] / base[n] for n in sorted(set(base) & set(measured))}
        if not ratios:
            return unmeasured
        slowdown = median(ratios.values())
        err = abs(slowdown - want) / want
        seen: dict[str, Any] = {"rate": rate, "slowdown": slowdown, "error": err, "benchmarks": ratios}
        reason = f"measured slowdown {slowdown:.2f}x of the {bench} at rate {rate:g}"
    else:
        if not measured.keys() & perf["target"].keys():
            return unmeasured
        err, rows = relative_error(measured, perf["target"])
        seen = {"rate": rate, "error": err, "benchmarks": rows}
        reason = f"{bench} medians at the live rate {rate:g} against the target device's"
    result = "WITHIN_TOLERANCE" if err <= tol else "OUT_OF_TOLERANCE"
    reason += f": error {err:.0%}, tolerance {tol:.0%}"
    return out.model_copy(update={"observed": seen, "result": result, "reason": reason})


def stun_tiers(report: dict[str, Any], relay: dict[str, Any] | None) -> None:
    """A Chromium session's network.webrtc_ice row names which tiers of its relay answered the pages' STUN requests
    (lds.network.udp_relay.StunPlan; `relay`: the runtime's udp_relay status, None without one)."""
    if not relay:
        return
    used = [f"tier {n} ×{relay[f'stun_tier{n}']}" for n in (1, 2, 3) if relay.get(f"stun_tier{n}")]
    note = (
        "STUN tiers off (webrtc_no_udp hide)"
        if relay.get("stun") is None
        else "STUN answered by " + (", ".join(used) if used else "no tier yet (no STUN request so far)")
    )
    for r in report.get("rows") or []:
        if r.get("parameter") == "network.webrtc_ice":
            r["reason"] = f"{r.get('reason') or ''}; {note}"


def build_report(
    rows: list[ExpectedRow],
    doc: DeviceSnapshotDoc,
    env: BrowserEnvironmentConfig,
    version: str,
    fontconfig: list[list[str]] | None,
    perf: dict[str, Any] | None,
    probe: dict[str, Any] | None = None,
    gpu_perf: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rows and counts by result. `version` expands {major}/{full}; `fontconfig` lists the family names of each
    font the session's fontconfig allows (runtime 'devicelab.run'); `probe` is the session's WebGL probe result
    (None: WebGL off, nothing to render); `gpu_perf` is throttle_row's perf of the GPU quota (throttling.gpu)."""
    out: list[ReportRow] = []
    for row in rows:
        if row.parameter in (THROTTLE, GPU_THROTTLE):  # gpu_perf: the GPU benchmarks under the GPU process's quota
            out.append(throttle_row(row, perf if row.parameter == THROTTLE else gpu_perf))
            continue
        row = session_labels(row, env)
        seen = observed(doc, row)
        plausible = row.reason.startswith(GPU_CANVAS) or (
            row.accuracy == "plausible"
            and row.reason.startswith((APPLIED_REASON["audio_arch"], APPLIED_REASON["font_platform"]))
        )
        if row.parameter == "render.form_controls" and (
            row.reason == COMPARED_REASON or row.reason.startswith(FORM_VERSION)
        ):
            out.append(compared_row(row, seen, missing_fonts=_missing_control_fonts(row.source, env, fontconfig)))
            continue
        if row.reason in (COMPARED_REASON, TLS_HELLO_SWITCHED) or (row.plan == "APPLY" and plausible):
            out.append(compared_row(row, seen, env.timezone, env.follow_exit, env.languages))
            continue
        result: ReportResult = (
            "MISMATCH" if row.plan == "APPLY" else "NOT_REQUESTED" if row.plan == "NOT_REQUESTED" else row.plan
        )
        if row.plan == "APPLY" and _same(row, seen, doc, env, version, fontconfig):
            result = "APPLIED"
        reason = row.reason
        if row.plan == "APPLY" and row.parameter in ("fingerprint.noise", "fingerprint.noise_readback"):
            result = "INFO"  # passed to the browser by its switch; compare the hash between sessions and profiles
            reason += "; a page cannot tell noise from the device's own output, so it is not verified here"
        if row.plan == "APPLY" and row.parameter == "fonts.platform":
            result = "INFO"  # passed by its switch; its effect is what render.text_metrics and canvas_text compare
            reason += "; its effect is checked by render.text_metrics and render.canvas_text"
        if row.plan == "APPLY" and seen is None and row.parameter in DEEP_PARAMETERS:
            result, reason = "INFO", f"{reason}; {UNOBSERVED_DEEP}"
        if row.plan == "APPLY" and row.parameter == TLS_TAI and seen is None:  # no echo is no other value
            result, reason = "INFO", f"{reason}; {UNOBSERVED_HELLO}"
        if result == "APPLIED" and row.parameter == "client_hints":
            reason += "; checked: platform, version, architecture, bitness, model, mobile"
            if doc.obs("platform", "ua_data") is None:
                reason += " (the page records no brands)"
            else:
                reason += ", explicit brand and version settings"
        if result == "MISMATCH" and row.parameter == "gpu.backend" and row.requested == "gpu" and seen in SOFTWARE:
            fallback = "SwiftShader" if seen == "SwiftShader" else "a software renderer"  # "host GPU" asked
            reason = f"no hardware GPU on this host: Chromium fell back to {fallback}"
        elif result == "MISMATCH":
            reason = "nothing observed" if seen is None else "the session shows another value than requested"
            reason += f" ({row.reason})" if row.reason else ""
        check = _probe_check(row, probe) if probe is not None and result == "APPLIED" else None
        if check and check[0]:
            reason = "; ".join(x for x in (reason, f"in-page: {check[1]}") if x)
        elif check:
            result, reason = "MISMATCH", f"the capture page shows the request, but {check[1]} ({row.reason})"
        out.append(ReportRow(**row.model_dump(exclude={"plan", "reason"}), observed=seen, result=result, reason=reason))
    if probe is not None:
        out.append(render_row(probe))
    out = settle(out)
    return {
        "rows": [r.model_dump(mode="json") for r in out],
        "summary": dict(Counter(r.result for r in out)),
    }


TEXT_CONTROLS = {"text", "number", "search", "date", "time", "datetime-local", "month", "week",
                 "file", "select", "button", "textarea"}  # fmt: skip
FONT_METRICS = {"box", "width", "height", "line-height", "font-family"}


def _missing_control_fonts(source: Any, env: BrowserEnvironmentConfig, fontconfig: list[list[str]] | None) -> set[str]:
    """Use real family names, excluding substitutes. Android resolves its own aliases through fonts.xml."""
    fonts = env.fonts
    have = {_key(f) for group in fontconfig or [] for f in group}
    if fonts and fontconfig is None:
        have = {_key(f) for f in fonts.families if f not in fonts.aliases} | {_key(f) for f in fonts.aliases.values()}
    platform = emulation.font_platform(env)
    missing = set()
    for control, style in _dict(source).items():
        family = str(_dict(style).get("font-family", "")).strip('"')
        if platform == "android" and family in ("Arial", "sans-serif", "monospace"):
            family = "Droid Sans Mono" if family == "monospace" else "Roboto"
        if family and (fontconfig is not None or fonts or platform) and _key(family) not in have:
            missing.add(control)
    return missing


def _control_difference(want: Any, got: Any, missing_fonts: set[str]) -> tuple[ReportResult, str]:
    if not isinstance(want, dict) or not isinstance(got, dict):
        return "MISMATCH", f"controls on device {want!r}, in session {got!r}"
    dependent = []
    for name in sorted(want.keys() | got.keys()):
        before, after = want.get(name), got.get(name)
        if before == after and name in want and name in got:
            continue
        if not isinstance(before, dict) or not isinstance(after, dict):
            return "MISMATCH", f"{name} control on device {before!r}, in session {after!r}"
        for prop in sorted(before.keys() | after.keys()):
            metric = name in TEXT_CONTROLS and name in missing_fonts and prop in FONT_METRICS
            if prop in before and prop in after and (before[prop] == after[prop] or metric):
                continue
            return "MISMATCH", f"{name} {prop} on device {before.get(prop)!r}, in session {after.get(prop)!r}"
        dependent.append(name)
    controls = ", ".join(dependent)
    return "UNSUPPORTED", f"the device font decides the metrics of {controls} and is unavailable in the session"


def compared_row(
    row: ExpectedRow,
    seen: Any,
    zone: str | None = None,
    follow_exit: bool = True,
    languages: list[str] | None = None,
    *,
    missing_fonts: set[str] | None = None,
) -> ReportRow:
    """The engine's own output on a capture recipe (resolve.COMPARED) against the device's: APPLIED when equal (LDS
    changes nothing: mechanism OWN, its accuracy). Form controls flag mismatches. `zone`, `follow_exit` and
    `languages`: the session's environment's (the zone it started with, whether the exit decided it, its languages),
    for browser.timezone_engine and browser.iframe_parity."""
    # drawn as the device's GPU class (resolve.GPU_CANVAS), a Mac's, Windows' WebAudio class (resolve.AUDIO_PLAUSIBLE)
    # or text (resolve.FONT_PLAUSIBLE): plausible, equal only by chance
    if row.plan == "APPLY":
        kept = row.model_dump(exclude={"plan", "reason"})
        if seen is not None and seen == row.source:
            return ReportRow(**kept, observed=seen, result="APPLIED", reason=f"{row.reason}: equal")
        why = (
            "the session's capture did not observe it"
            if seen is None
            else "nothing to compare with"
            if row.source is None
            else "differs, as a plausible value may"
        )
        return ReportRow(**kept, observed=seen, result="INFO", reason=f"{row.reason}: {why}")
    base = row.model_dump(exclude={"plan", "reason", "mechanism", "accuracy", "alternative"})
    if seen is None:
        return ReportRow(**base, observed=None, result="INFO", reason="the session's capture did not observe it")
    note, want, got = "", row.source, seen
    if row.parameter == TZ_ENGINE and isinstance(seen, dict) and isinstance(row.source, dict):
        note, want, got = timezone_engine_part(row.source, seen, zone, follow_exit)
        if want is None:
            return ReportRow(**base, observed=seen, result="INFO", reason=f"{note}; tzdata here has no such zone")
    if row.parameter == IFRAME_PARITY and languages and isinstance(want, dict):
        note, want = iframe_parity_part(want, seen, languages, follow_exit)
    if got == want:
        acc = accuracy.of("", OWN, parameter=row.parameter)
        same = TLS_HELLO_EQUAL if row.reason == TLS_HELLO_SWITCHED else OWN_EQUAL
        why = "; ".join(x for x in (note, same) if x)
        return ReportRow(**base, observed=seen, mechanism=OWN, accuracy=acc, result="APPLIED", reason=why)
    if row.parameter == "render.form_controls":
        if row.reason.startswith(FORM_VERSION):
            why = row.reason
        else:
            result, why = _control_difference(want, got, missing_fonts or set())
            if result == "MISMATCH":
                return ReportRow(**base, observed=seen, mechanism=OWN, result=result, reason=why)
    else:
        why = "; ".join(x for x in (note, COMPARED[row.parameter][1]) if x)
    if note:
        why += f": {got} where {want}"
    return ReportRow(**base, observed=seen, mechanism="UNSUPPORTED", result="UNSUPPORTED", reason=why,
                     alternative=ON_DEVICE)  # fmt: skip


TZ_ENGINE = "browser.timezone_engine"
IFRAME_PARITY = "browser.iframe_parity"
OWN_EQUAL = "the engine's own value equals the device's; LDS changes nothing"
TLS_HELLO_EQUAL = "the session's ClientHello, Trust Anchor IDs off, equals the device's; LDS changes nothing else"
DEEP_PARAMETERS = frozenset(f"{category}.{name}" for category, names in DEEP.items() for name in names)
UNOBSERVED_DEEP = "applied, not measured: only the public capture page reads it, once, after its runs"
UNOBSERVED_HELLO = (
    "the session's capture did not observe its ClientHello (no network echo: Settings → Diagnostics tls_echo_url)"
)
TZ_LOCALE_BOUND = ("calendar", "numbering_system", "hour_cycle")


def tzdata_offsets(zone: str, year: int) -> dict[str, float] | None:
    """getTimezoneOffset of 1 Jan and 1 Jul of `year` in `zone` by this host's tzdata (minutes west of UTC)."""
    import datetime as dt
    import zoneinfo

    try:
        tz = zoneinfo.ZoneInfo(zone)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return None
    out: dict[str, float] = {}
    for key, month in (("offset_jan", 1), ("offset_jul", 7)):
        off = dt.datetime(year, month, 1, tzinfo=tz).utcoffset() or dt.timedelta()
        out[key] = -off.total_seconds() / 60
    return out


def timezone_engine_part(
    source: dict[str, Any], seen: dict[str, Any], started: str | None = None, follow_exit: bool = True
) -> tuple[str, dict[str, Any] | None, Any]:
    """browser.timezone_engine's compared part (note, expected, observed). Where the session's zone and locale are
    the capture's: the whole value. Where the exit (follow_exit, resolve.EXIT_PLACE) or the profile decided them:
    the zone's offsets against tzdata's for `started`, the zone the session started with (else the engine's name,
    ICU's legacy ones as tzdata's: Ubuntu's tzdata without tzdata-legacy has no Asia/Calcutta), as an engine with
    older zone rules shows other offsets; the locale-bound fields against the device's where the locale is its; the
    zone, its names and its local mean time (1113, whose ICU and tzdata links differ) are the place's, not compared."""
    zone, locale = seen.get("time_zone"), seen.get("locale")
    if (zone, locale) == (source.get("time_zone"), source.get("locale")):
        return "", source, seen
    how = ("the session's exit decides them at start (follow_exit)" if follow_exit else
           "the profile decides them (follow_exit off; without a zone of its own the network's exit's)")  # fmt: skip
    note = f"zone {zone} and locale {locale}: {how}, not compared with the capture's; compared: the zone's offsets"
    if zone == source.get("time_zone"):
        want: dict[str, Any] | None = {k: source.get(k) for k in ("offset_jan", "offset_jul")}
    else:
        import datetime as dt

        want, name = None, "it"
        for z in dict.fromkeys(x for x in (started, ICU_LEGACY.get(str(zone), zone)) if x):  # the started one first
            if (want := tzdata_offsets(str(z), dt.datetime.now(dt.UTC).year)) is not None:
                name = z
                break
        note += f" (tzdata's for {name})"
    if want is not None and locale == source.get("locale"):
        want |= {k: source.get(k) for k in TZ_LOCALE_BOUND}
        note += " and the locale's calendar, numbering and hour cycle"
    return note, want, {k: seen.get(k) for k in want or {}}


def iframe_parity_part(
    source: dict[str, Any], seen: Any, languages: list[str], follow_exit: bool = True
) -> tuple[str, dict[str, Any]]:
    """browser.iframe_parity's expected value (note, expected). An iframe's navigator.languages are its window's, the
    session's: where those are not the device's (the exit's at start with follow_exit, else the profile's), the
    iframe's languages are compared with the session's (all of them, or the primary only as WebKit shows them), the
    rest and `differs` (what the iframe answers unlike its window) with the device's (a German exit must not make a
    Russian Mac's Safari
    identity's iframe UNSUPPORTED while it agrees with its window)."""
    frame, mine = source.get("iframe"), seen.get("iframe") if isinstance(seen, dict) else None
    if not isinstance(frame, dict):
        return "", source
    device = frame.get("languages")
    if not isinstance(device, list) or device in (list(languages), list(languages[:1])):  # none captured, or the same
        return "", source
    shown = mine.get("languages") if isinstance(mine, dict) else None
    own = shown if shown in (list(languages), list(languages[:1])) else list(languages)
    how = "the session's exit decides them at start (follow_exit)" if follow_exit else "the profile decides them"
    note = f"languages {own}: {how}, compared with the session's, not the capture's {device}"
    return note, {**source, "iframe": {**frame, "languages": own}}


def settle(rows: list[ReportRow]) -> list[ReportRow]:
    """A row nothing applied to (UNSUPPORTED, NOT_REQUESTED, no working mechanism) states no accuracy."""
    return [
        r
        if r.result not in ("UNSUPPORTED", "NOT_REQUESTED") and accuracy.working(r.mechanism)
        else r.model_copy(update={"accuracy": None})
        for r in rows
    ]
