"""Device Lab sessions. Real Chromium (as lds): a lab profile of a weaker device is applied to an ephemeral browser
profile and the capture page inside it verifies WebGL caps, fonts, audio output, display and identity (GPU strings
the device's, GPU identity auto), CPU throttling is calibrated against the device; the next session
inherits nothing; manual throttling is measured; a bundle imported on a second machine runs there (UC-005).
Without a browser (as root, a fake runtime): refusals, the session lifecycle around jobs and restarts, the live rate
restored after a failed measurement."""

import asyncio
import base64
import copy
import json
import platform
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from lds.api.app import create_app
from lds.core.config import Settings
from lds.core.container import Container
from lds.core.errors import LdsError
from lds.core.paths import run_dir
from lds.devicelab import engines, tls, webrtc
from lds.devicelab.resolve import COMPARED, OWN, HostInfo
from lds.devicelab.schemas import CONTROL_SET, GPU_SET, DeviceSnapshotDoc
from lds.diagnostics.browser import CAPTURE_PAGE
from lds.models.orm import LabSession
from lds.platform import cpu_quota
from lds.platform.linux import cgroup
from lds.runtime import control
from lds.services import accuracy
from tests.conftest import chromium_or_skip, no_webkitgtk, record_gpu_baseline, webkit_or_fail
from tests.unit.test_devicelab_report import DROPPED, FONTS, host_doc, weaker_device

needs_page = pytest.mark.skipif(not CAPTURE_PAGE.is_file(), reason="the capture page is not built (npm run build)")
needs_tools = pytest.mark.skipif(
    not (shutil.which("pulseaudio") and shutil.which("fc-list")), reason="pulseaudio or fontconfig missing"
)
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
HOST_FONTS = {"DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif"}  # what capture-host.json saw on this host
PERFORMANCE_ONLY = {
    "browser": False,
    "display": False,
    "webgl": False,
    "audio": False,
    "fonts": False,
    "performance": True,
}


def libm_rows() -> set[str]:
    """capture-host.json's Linux renders audio with its own libm, glibc 2.41's, and a Linux profile with the host's: an
    older glibc (Ubuntu 24.04's 2.39) rounds some last bits otherwise, and the report has to say so."""
    libc, version = platform.libc_ver()
    older = libc == "glibc" and tuple(int(n) for n in version.split(".")[:2]) < (2, 41)
    return {"audio.offline_render_hash", "audio.offline_render_masked"} if older else set()


def right_fonts(row: dict) -> bool:
    """The session shows the requested families. Under this host's own Linux it also finds the further names their
    files have here (fonts-dejavu-extra's condensed faces: "DejaVu Serif,DejaVu Serif Condensed"), which the device of
    the fixtures has not, and the report has to say so."""
    listed = subprocess.run(["fc-list", "--format", "%{family}\\n"], capture_output=True, text=True, check=True).stdout
    faces = [line.split(",") for line in listed.splitlines()]
    further = {n for first, *more in faces if first in row["requested"] for n in more}
    seen, wanted = set(row["observed"] or []), set(row["requested"])
    return wanted <= seen <= wanted | further and row["result"] == ("APPLIED" if seen == wanted else "MISMATCH")


def mismatches(got: dict) -> dict:
    known = libm_rows()
    if "fonts.families" in got and right_fonts(got["fonts.families"]):
        known.add("fonts.families")
    return {p: r for p, r in got.items() if r["result"] == "MISMATCH" and p not in known}


async def need_patched_build(container):
    chromium_or_skip()
    if "webgl_caps" not in (await container.extras["device_lab"].host_info()).features:
        pytest.skip("the default Chromium build lacks LDS patch 0005 (webgl_caps)")
    await record_gpu_baseline(container)


async def lab_profile(api, doc, **body):
    snap = (await api.post("/device-lab/snapshots", json={"doc": doc})).json()
    assert snap["validation_status"] != "INVALID", snap["validation"]
    r = await api.post(
        "/device-lab/profiles", json={"name": doc["device"]["name"], "source_snapshot_id": snap["id"], **body}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def session(api, container, profile_id, **body):
    r = await api.post("/device-lab/sessions", json={"profile_id": profile_id, **body})
    assert r.status_code == 202, r.text
    job = await container.jobs.wait(r.json()["job_id"], timeout=900)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert job.status == "succeeded" and s["status"] == "running", (job.error, s["status"], s["status_reason"])
    return s


def rows(s):
    return {r["parameter"]: r for r in s["validation_report"]["rows"]}


async def verify(api, s):
    r = await api.post(f"/device-lab/sessions/{s['id']}/verify", timeout=900)
    assert r.status_code == 200, r.text
    return r.json()


async def stop(api, s):
    r = await api.post(f"/device-lab/sessions/{s['id']}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopped" and r.json()["end_time"], r.text
    assert r.json()["browser_profile_id"] is None  # the ephemeral browser profile is deleted
    assert (await api.get(f"/profiles/{s['browser_profile_id']}")).status_code == 404


@pytest.mark.chromium
@needs_page
@needs_tools
async def test_a_weaker_device_is_applied_verified_and_not_inherited(api, container):
    await need_patched_build(container)
    weaker = await lab_profile(
        api,
        weaker_device(),
        enabled_adapters={"performance": True},
        performance_settings={"mode": "relative"},
        # the captured zone, set explicitly and kept (R4 and follow_exit, on by default: else the exit's)
        configuration_settings={"browser": {"timezone": "UTC", "follow_exit": False}},
    )
    s = await session(api, container, weaker["id"])
    got = rows(s)
    for p in (
        "gpu.webgl.extensions",
        "gpu.webgl.limits.MAX_TEXTURE_SIZE",
        "gpu.webgl2.available",
        "audio.sample_rate",
        "audio.max_channel_count",
        "display.screen",
        "display.viewport",
        "display.device_pixel_ratio",
        "browser.languages",
        "browser.timezone",
    ):
        assert got[p]["result"] == "APPLIED", got[p]
    assert (
        got["gpu.webgl.limits.MAX_TEXTURE_SIZE"]["observed"] == 4096
        and got["gpu.webgl2.available"]["observed"] is False
    )
    # enforced, not only reported: texImage2D and WebGL2 in an OffscreenCanvas and a worker, one render
    assert "4097 fails with INVALID_VALUE" in got["gpu.webgl.limits.MAX_TEXTURE_SIZE"]["reason"]
    assert (
        "or a worker" in got["gpu.webgl2.available"]["reason"] and got["gpu.webgl.render_check"]["result"] == "APPLIED"
    )
    assert got["fonts.families"]["requested"] == FONTS and right_fonts(got["fonts.families"]), got["fonts.families"]
    assert (got["audio.sample_rate"]["observed"], got["audio.max_channel_count"]["observed"]) == (48000, 6)
    # GPU identity auto is the device's strings, on SwiftShader too; this device is derived from the
    # host's capture, so they are SwiftShader's (the engine's substitution: test_native_identity_farbling.py)
    for p in ("gpu.webgl.unmasked_renderer", "gpu.webgl.unmasked_vendor"):
        assert got[p]["result"] == "APPLIED" and got[p]["observed"] == got[p]["requested"], got[p]
    assert "SwiftShader" in got["gpu.webgl.unmasked_renderer"]["observed"]
    # the device is this host's capture, its CPU canvas drawn with this host's own code: with AVX-512 Skia's ML4, not
    # a Linux Chrome's x86-64-v3; the session draws with the class whose output on this build is the capture's
    cpu = got["render.canvas_cpu"]
    assert cpu["result"] == "APPLIED", cpu
    from lds.runtime.browser import emulation  # /proc/cpuinfo, CPUID on Windows

    if "avx512f" in emulation.host_cpu_flags():
        assert "x64-ml4: the class whose output" in cpu["reason"], cpu
        assert s["application_results"]["env"]["raster_arch"] == "x64-ml4"
    assert not (bad := mismatches(got)), bad
    # the capture page's engine output in the session against the device's (this host's own capture): V8's
    # Math and the CPU's NaN are the device's here; the rest is APPLIED when equal, UNSUPPORTED with a reason if not
    for p in ("cpu.math", "cpu.nan_sign"):
        assert (got[p]["result"], got[p]["mechanism"], got[p]["accuracy"]) == ("APPLIED", OWN, "bit_exact"), got[p]
    for p in COMPARED:
        if got[p]["source"] is None:  # a signal of a newer collector than capture-host.json's (1.9.0)
            assert got[p]["result"] == "NOT_REQUESTED", got[p]
        else:
            told = ("APPLIED", "UNSUPPORTED", "MISMATCH") if p in libm_rows() else ("APPLIED", "UNSUPPORTED")
            assert got[p]["result"] in told and got[p]["observed"] is not None, got[p]
    assert got["render.canvas_noise"]["result"] == "INFO" and got["render.canvas_noise"]["observed"]["exact"] is True
    for r in got.values():  # accuracy on every row something applies, on no other
        applied = r["result"] not in ("UNSUPPORTED", "NOT_REQUESTED") and accuracy.working(r["mechanism"])
        assert (r["accuracy"] in accuracy.LEVELS) if applied else r["accuracy"] is None, r
    assert got["platform.user_agent"]["accuracy"] == "bit_exact"

    cal = s["benchmark_results"]["calibration"]  # relative throttling without a calibration: the session made one
    assert cal["iterations"][0]["rate"] == 1.0 and len(cal["iterations"]) >= 2 and cal["rate"] > 1, cal
    assert s["application_results"]["emulation"]["cpu_throttling_rate"] == cal["rate"]
    perf = got["cpu_throttling_rate"]
    if perf["result"] != "WITHIN_TOLERANCE":  # a busy host: measure once more before judging
        s = await verify(api, s)
        perf = rows(s)["cpu_throttling_rate"]
    assert perf["requested"] == 1.0 and perf["observed"]["rate"] == cal["rate"]  # the resolver's request stays shown
    assert set(perf["observed"]["benchmarks"]) >= {"cpu.matmul", "cpu.sort"}
    # honest either way: within means error <= 25 %, otherwise the error is reported
    print("relative throttling:", cal["rate"], [round(i["error"], 3) for i in cal["iterations"]], perf["reason"])
    assert (perf["result"] == "WITHIN_TOLERANCE") == (perf["observed"]["error"] <= 0.25), perf
    assert (
        perf["result"] in ("WITHIN_TOLERANCE", "OUT_OF_TOLERANCE")
        and f"{perf['observed']['error']:.0%}" in perf["reason"]
    )
    assert s["runtime_version"]["lds"] and "webgl_caps" in s["runtime_version"]["features"]
    assert s["profile_doc"]["resolved"]["env"]["webgl_caps"]["webgl2"] is False
    first = s["browser_profile_id"]
    assert (await api.delete(f"/device-lab/sessions/{s['id']}")).status_code == 409  # running
    await stop(api, s)

    # the next session, without restrictions, starts from nothing of the first one
    plain = await lab_profile(api, host_doc(), enabled_adapters={"webgl": False, "audio": False, "fonts": False})
    s2 = await session(api, container, plain["id"])
    assert s2["browser_profile_id"] != first
    env = s2["application_results"]["env"]
    assert not any(env.get(k) for k in ("webgl_caps", "fonts", "audio_output", "cpu_throttling_rate")), env
    off = {r["adapter"]: r["result"] for r in s2["validation_report"]["rows"] if r["parameter"] == "*"}
    assert off == dict.fromkeys(("webgl", "audio", "fonts", "performance"), "NOT_REQUESTED"), off
    assert s2["application_results"]["fontconfig"] is None  # the host's own fontconfig
    assert s2["application_results"]["emulation"]["cpu_throttling_rate"] is None
    res = await control.call(
        container.browsers.socket_path(s2["browser_profile_id"]),
        "devicelab.run",
        {"bench": [], "fonts": True, "timeout": 120},
        timeout=150,
    )
    seen = DeviceSnapshotDoc.model_validate(res["doc"]).value
    assert seen("gpu", "webgl2.available") is True and seen("gpu", "webgl.limits")["MAX_TEXTURE_SIZE"] == 8192
    assert set(seen("gpu", "webgl.extensions")) >= set(DROPPED)  # the extensions the first session hid
    assert set(seen("fonts", "families")) >= HOST_FONTS  # every font of the host, not the first session's two
    assert (seen("audio", "sample_rate"), seen("audio", "max_channel_count")) == (44100, 2)  # PulseAudio's default
    again = await verify(api, s2)
    assert again["validation_report"]["verified_at"] > s2["validation_report"]["verified_at"]
    assert again["validation_report"]["summary"] == s2["validation_report"]["summary"]
    await stop(api, s2)
    assert (await api.delete(f"/device-lab/sessions/{s2['id']}")).status_code == 200
    assert (await api.get(f"/device-lab/sessions/{s2['id']}")).status_code == 404


@pytest.mark.chromium
@needs_page
@needs_tools
async def test_a_device_from_a_fresh_capture_of_this_host_comes_back_without_a_mismatch(api, container):
    """capture-host.json is collector 1.9.0's, without the signals of later collectors. A session's capture by the
    current collector made into a device, and a session of that device here: every compared signal is the capture's
    (APPLIED) or says why not (UNSUPPORTED), none MISMATCH."""
    await need_patched_build(container)
    cfg = {"browser": {"timezone": "UTC", "follow_exit": False}}
    plain = await lab_profile(api, host_doc(), enabled_adapters={"webgl": False, "audio": False, "fonts": False},
                              configuration_settings=cfg)  # fmt: skip
    s = await session(api, container, plain["id"])
    res = await control.call(
        container.browsers.socket_path(s["browser_profile_id"]),
        "devicelab.run",
        {"bench": [], "fonts": True, "timeout": 120},
        timeout=150,
    )
    await stop(api, s)
    doc = res["doc"]
    doc["device"] = {**doc["device"], "name": "This host now", "description": "a session's capture, current collector"}
    assert DeviceSnapshotDoc.model_validate(doc).collector_version != host_doc()["collector_version"]
    s = await session(api, container, (await lab_profile(api, doc, configuration_settings=cfg))["id"])
    got = rows(s)
    assert not (bad := mismatches(got)), bad
    for p in COMPARED:
        if got[p]["source"] is not None:
            assert got[p]["result"] in ("APPLIED", "UNSUPPORTED", "INFO") and got[p]["reason"], got[p]
    print("uncaptured by the current collector here:", sorted(p for p in COMPARED if got[p]["source"] is None))
    await stop(api, s)


def host_device() -> dict:
    """This host's capture as a device whose family list is all its fonts. The capture drew its emoji in colour: its
    sans-serif then was a font the probe did not list (complete false), without an emoji glyph of its own. Such a
    device's sans-serif is DejaVu Sans, whose own monochrome glyph Blink draws first (measured: with Noto
    Sans as sans-serif the hidden Noto Color Emoji draws it in colour)."""
    d = copy.deepcopy(host_doc())
    cov = next(o for o in d["observations"] if (o["category"], o["name"]) == ("fonts", "coverage"))
    cov["value"] = {**cov["value"], "emoji": "mono"}
    return d


def phone_device() -> dict:
    """A phone class from the host's real capture: limits above stock SwiftShader's (16384
    textures and renderbuffers, 16 uniform blocks, MAX_ELEMENT_INDEX 2^32-2) and mediump/lowp measured in binary16."""
    d = host_device()
    d["device"] = {**d["device"], "name": "Phone class test device", "description": "derived from capture-host.json"}
    big = {"MAX_TEXTURE_SIZE": 16384, "MAX_RENDERBUFFER_SIZE": 16384}
    fp16 = {f"{s}.{k}": 23 if k == "HIGH_FLOAT" else 10 for s in ("VERTEX_SHADER", "FRAGMENT_SHADER")
            for k in ("LOW_FLOAT", "MEDIUM_FLOAT", "HIGH_FLOAT")}  # fmt: skip
    for o in d["observations"]:
        if (o["category"], o["name"]) == ("gpu", "webgl.limits"):
            o["value"] = {**o["value"], **big}
        elif (o["category"], o["name"]) == ("gpu", "webgl2.limits"):
            o["value"] = {**o["value"], **big, "MAX_VERTEX_UNIFORM_BLOCKS": 16, "MAX_FRAGMENT_UNIFORM_BLOCKS": 16,
                          "MAX_ELEMENT_INDEX": 4294967294}  # fmt: skip
        elif (o["category"], o["name"]) == ("gpu", "webgl.computed_precision"):
            o["value"] = fp16
    return d


@pytest.mark.chromium
@needs_page
async def test_a_phone_class_on_swiftshader_raises_limits_rounds_mediump_and_draws_its_canvas(api, container):
    await need_patched_build(container)
    features = (await container.extras["device_lab"].host_info()).features
    if not {"swiftshader_limits", "swiftshader_fp16"} <= features:
        pytest.skip("the default Chromium build lacks LDS patches 0023 and 0024")
    # SwiftShader asked for: "auto" is the host's GPU where there is one (an Apple Silicon Mac). The raster is left
    # to this host: Chromium then draws the 2D canvas on SwiftShader at the class's binary16 (GPU_CANVAS); a device
    # class draws it on the CPU in that class's code paths (test_swiftshader_class.py, SB8)
    cfg = {"browser": {"timezone": "UTC"}, "webgl": {"backend": "swiftshader"}, "cpu": {"cpu_class": "host"}}
    p = await lab_profile(api, phone_device(), configuration_settings=cfg)
    s = await session(api, container, p["id"])
    got = rows(s)
    try:
        for name, value in (("MAX_TEXTURE_SIZE", 16384), ("MAX_RENDERBUFFER_SIZE", 16384),
                            ("MAX_VERTEX_UNIFORM_BLOCKS", 16), ("MAX_ELEMENT_INDEX", 4294967294)):  # fmt: skip
            r = got[f"gpu.webgl.limits.{name}"]
            assert (r["result"], r["observed"], r["accuracy"]) == ("APPLIED", value, "bit_exact"), r
            assert "raised limits (patch 0023)" in r["reason"], r
        # enforced at 16384 in the page and a worker, not only reported (the session's in-page check)
        assert "16385 fails with INVALID_VALUE" in got["gpu.webgl.limits.MAX_TEXTURE_SIZE"]["reason"]
        r = got["gpu.webgl.computed_precision"]  # the session's capture page measured binary16 mediump/lowp
        assert (r["result"], r["mechanism"], r["accuracy"]) == ("APPLIED", "EMULATED (LDS patch)", "class"), r
        assert r["observed"] == r["source"] and r["observed"]["FRAGMENT_SHADER.MEDIUM_FLOAT"] == 10, r
        r = got["render.canvas_geometry"]  # the host's stock canvas is fp32: the phone class's GPU canvas differs
        assert (r["result"], r["accuracy"]) == ("INFO", "plausible") and "differs" in r["reason"], r
        assert r["observed"] != r["source"]
        assert got["gpu.webgl.render_check"]["result"] == "APPLIED"
        assert not (bad := mismatches(got)), bad
    finally:
        await stop(api, s)


EXT_GAINED = ["EXT_render_snorm", "EXT_texture_norm16", "WEBGL_blend_func_extended", "WEBGL_provoking_vertex",
              "WEBGL_render_shared_exponent"]  # fmt: skip


def msaa_device() -> dict:
    """A device class from the host's real capture with what SwiftShader lacks stock: the Pixel 9a's
    Vulkan extensions beyond it and 8 and 16 samples at the standard locations (count + 1 coverage levels)."""
    d = host_device()
    d["device"] = {**d["device"], "name": "MSAA class test device", "description": "derived from capture-host.json"}
    for o in d["observations"]:
        key = (o["category"], o["name"])
        if key == ("gpu", "webgl.extensions"):
            o["value"] = sorted({*o["value"], "WEBGL_blend_func_extended"})
        elif key == ("gpu", "webgl2.extensions"):
            o["value"] = sorted({*o["value"], *EXT_GAINED})
        elif key == ("gpu", "webgl2.limits"):
            o["value"] = {**o["value"], "MAX_SAMPLES": 16}
        elif key == ("gpu", "webgl2.samples"):  # MAX_SAMPLES is what every required format supports
            o["value"] = {fmt: [16, 8, 4] for fmt in o["value"]}
        elif key == ("gpu", "webgl2.msaa_levels"):
            o["value"] = {"1": 2, "4": 5, "8": 9, "16": 17}
    return d


@pytest.mark.chromium
@needs_page
async def test_the_device_extensions_and_msaa_swiftshader_lacks_stock_are_applied_and_measured(api, container):
    await need_patched_build(container)
    features = (await container.extras["device_lab"].host_info()).features
    if not {"swiftshader_limits", "swiftshader_ext", "swiftshader_msaa"} <= features:
        pytest.skip("the default Chromium build lacks LDS patches 0023 and 0025")
    cfg = {"browser": {"timezone": "UTC"}, "webgl": {"backend": "swiftshader"}}
    p = await lab_profile(api, msaa_device(), configuration_settings=cfg)
    s = await session(api, container, p["id"])
    got = rows(s)
    try:
        for ctx in ("webgl", "webgl2"):  # the session's own getSupportedExtensions() equals the device's list
            r = got[f"gpu.{ctx}.extensions"]
            assert (r["result"], r["accuracy"]) == ("APPLIED", "bit_exact") and "patch 0025" in r["reason"], r
            assert f"gpu.{ctx}.extensions.missing_on_host" not in got
        assert set(EXT_GAINED) <= set(got["gpu.webgl2.extensions"]["observed"])
        r = got["gpu.webgl.limits.MAX_SAMPLES"]
        assert (r["result"], r["observed"]) == ("APPLIED", 16), r
        r = got["gpu.webgl2.samples"]
        assert r["result"] == "APPLIED" and r["observed"]["RGBA8"] == [16, 8, 4], r
        r = got["gpu.webgl2.msaa_levels"]  # measured by the session's capture page on SwiftShader's 8 and 16 samples
        assert (r["result"], r["accuracy"], r["mechanism"]) == ("APPLIED", "class", "NATIVE (LDS patch)"), r
        assert r["observed"] == {"1": 2, "4": 5, "8": 9, "16": 17}, r
        assert not (bad := mismatches(got)), bad
    finally:
        await stop(api, s)


ESSL_RENDERER = "ANGLE (ARM, Mali-G715, OpenGL ES 3.2)"  # Vanadium on the Pixel 9a: ANGLE on OpenGL ES
# a GPU's errors (log2 of the largest at the capture page's inputs), each within a factor 8 of LDS's math mode
GPU_MATH = {"sin": -21.6, "cos": -21.5, "tan": -17.2, "asin": -22.9, "acos": -22.0, "atan": -22.8, "exp": -22.3,
            "exp2": -22.6, "log": -22.4, "log2": -22.5, "pow": -21.9, "sqrt": -23.9, "inversesqrt": -23.1,
            "sin_large": -12.4}  # fmt: skip


def drawing_device() -> dict:
    """A device class from the host's real capture with an OpenGL ES GPU's identity and translated shaders
    and a GPU's drawing traits: dithered low-bit targets, 8-bit truncated filtering weights, few-ulp math. The
    shader hashes are a placeholder: the check is the language. A Mali comes only with an ARM CPU (the profile check
    gpu_cpu_mismatch): the identity is an arm64 Linux's (UA-CH architecture, navigator.platform, user agent)."""
    d = host_device()
    d["device"] = {**d["device"], "name": "GPU drawing class test device", "description": "derived from capture-host.json"}
    arm = {"architecture": "arm", "navigator_platform": "Linux aarch64"}
    for o in d["observations"]:
        if o["category"] == "platform" and o["name"] in arm:
            o["value"] = arm[o["name"]]
        elif (o["category"], o["name"]) == ("platform", "user_agent"):
            o["value"] = o["value"].replace("Linux x86_64", "Linux aarch64")
    values = {
        "webgl.unmasked_vendor": "Google Inc. (ARM)",
        "webgl.unmasked_renderer": ESSL_RENDERER,
        "webgl.translated_shader": {"language": "essl", "vertex": "0" * 64, "fragment": "1" * 64},
        "webgl.dither": {"RGB565": True, "RGBA4": True, "RGB5_A1": True, "pattern": "2" * 64},
        "webgl.filtering": {"bits": 8, "rounding": "floor"},
        "webgl.math": GPU_MATH,
    }
    for o in d["observations"]:
        if o["category"] == "gpu" and o["name"] in values:
            o["value"] = values[o["name"]]
    return d


@pytest.mark.chromium
@needs_page
async def test_translated_shaders_and_gpu_drawing_traits_are_applied_and_measured(api, container):
    await need_patched_build(container)
    if not {"angle_shader_output", "swiftshader_render"} <= (await container.extras["device_lab"].host_info()).features:
        pytest.skip("the default Chromium build lacks LDS patches 0026 and 0027")
    # the CPU class stays this host's: the arm64 identity's own class would draw the 2D canvas and audio unlike
    # the x86 capture it is derived from
    cfg = {"browser": {"timezone": "UTC"}, "webgl": {"identity": "device", "backend": "swiftshader"},
           "cpu": {"cpu_class": "host"}}  # fmt: skip
    p = await lab_profile(api, drawing_device(), configuration_settings=cfg)
    s = await session(api, container, p["id"])
    got = rows(s)
    try:
        r = got["gpu.webgl.translated_shader"]  # the session's capture page reads ESSL on SwiftShader
        assert (r["result"], r["accuracy"], r["mechanism"]) == ("APPLIED", "class", "EMULATED (LDS patch)"), r
        assert r["observed"]["language"] == "essl" and "patch 0026" in r["reason"], r
        assert "WEBGL_debug_shaders" in got["gpu.webgl.extensions"]["observed"]
        assert "gpu.webgl.extensions.hidden_by_identity" not in got
        r = got["gpu.webgl.dither"]  # the stock emulateDithering
        assert (r["result"], r["accuracy"], r["mechanism"]) == ("APPLIED", "plausible", "NATIVE"), r
        r = got["gpu.webgl.filtering"]
        assert (r["result"], r["accuracy"]) == ("APPLIED", "plausible") and r["observed"]["bits"] == 8, r
        assert r["observed"]["rounding"] == "floor" and r["mechanism"] == "NATIVE (LDS patch)", r
        r = got["gpu.webgl.math"]
        assert (r["result"], r["accuracy"]) == ("APPLIED", "plausible") and r["observed"]["sin"] <= -20, r
        assert not (bad := mismatches(got)), bad
    finally:
        await stop(api, s)


@pytest.mark.chromium
@needs_page
async def test_manual_throttling_is_measured(api, container):
    chromium_or_skip()
    await record_gpu_baseline(container)  # the throttling check reads the host's WebGL limits
    prof = await lab_profile(
        api, host_doc(), enabled_adapters=PERFORMANCE_ONLY, performance_settings={"mode": "manual", "cpu_rate": 3}
    )
    s = await session(api, container, prof["id"])
    perf = rows(s)["cpu_throttling_rate"]
    print("manual throttling:", perf["reason"])
    assert perf["requested"] == 3 and perf["observed"]["rate"] == 3 and perf["observed"]["slowdown"] > 1.5, perf
    assert (perf["result"] == "WITHIN_TOLERANCE") == (perf["observed"]["error"] <= 0.25), perf
    cs = s["benchmark_results"]["control_set"]
    assert cs["rate"] == 3 and set(cs["rate_1"]) == set(cs["rate_r"]) and len(cs["rate_1"]) >= 4
    assert s["application_results"]["emulation"]["cpu_throttling_rate"] == 3
    # nothing restricted WebGL: the host's own is this build's baseline
    seen = container.extras["device_lab"].webgl_host[s["runtime_version"]["build"]["id"]]
    assert (
        seen["webgl.limits"]["MAX_TEXTURE_SIZE"] >= 8192  # SwiftShader's 8192 without a GPU, else the GPU's
        and "EXT_texture_filter_anisotropic" in seen["webgl.extensions"]
    )
    # the user chose the rate: a calibration would run the session at a rate the report does not judge
    r = await api.post(f"/device-lab/sessions/{s['id']}/calibrate", json={"save_to_profile": True})
    assert r.status_code == 409, r.text
    await stop(api, s)


@pytest.mark.chromium
@needs_page
@needs_tools
async def test_a_bundle_imported_on_another_machine_starts_a_session_there(api, container, tmp_path):
    await need_patched_build(container)
    weaker = await lab_profile(api, weaker_device())
    bundle = (await api.post("/device-lab/export/bundle", json={"profile_ids": [weaker["id"]]})).content
    settings = Settings(
        data_dir=tmp_path / "machine-b", port=8765, start_timeout_s=60, min_free_disk_mb=10, min_free_ram_mb=64,
        desktop_session=False,
    )
    other = Container(settings)
    await other.start()
    try:
        token = (settings.data_dir / "cli-token").read_text().strip()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(other, manage_lifecycle=False)),
            base_url="http://127.0.0.1:8765/api/v1",
            headers={"Authorization": f"Bearer {token}"},
            timeout=120,
        ) as api_b:
            r = await api_b.post("/device-lab/import", files={"file": ("lab.ldslab", bundle)}, data={"mode": "apply"})
            assert r.status_code == 200 and r.json()["counts"]["created"] == 3, r.text
            s = await session(api_b, other, weaker["id"])
            got = rows(s)
            for p in (
                "gpu.webgl.extensions",
                "gpu.webgl.limits.MAX_TEXTURE_SIZE",
                "audio.sample_rate",
            ):
                assert got[p]["result"] == "APPLIED", got[p]
            assert right_fonts(got["fonts.families"]), got["fonts.families"]
            assert s["profile_doc"]["profile"]["source_snapshot_id"] == weaker["source_snapshot_id"]
            await stop(api_b, s)
    finally:
        await other.browsers.stop_all()
        await other.stop()
        shutil.rmtree(run_dir(settings.data_dir), ignore_errors=True)


# ---- without a browser ---------------------------------------------------------------------------------------------
@needs_page
async def test_refusals(api, container):
    bad = host_doc()
    next(o for o in bad["observations"] if (o["category"], o["name"]) == ("cpu", "model")).update(
        value="i7", status="available"
    )
    snap = (await api.post("/device-lab/snapshots", json={"doc": bad})).json()
    assert snap["validation_status"] == "INVALID"
    prof = (await api.post("/device-lab/profiles", json={"name": "bad", "source_snapshot_id": snap["id"]})).json()
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})
    assert r.status_code == 422 and r.json()["code"] == "invalid_profile", r.text
    assert any(i["code"] == "source_invalid" for i in r.json()["details"])
    assert (await api.post("/device-lab/sessions", json={"profile_id": "nope"})).status_code == 404
    assert (await api.post("/device-lab/sessions/nope/verify")).status_code == 404
    assert (await api.get("/device-lab/sessions")).json() == {"items": [], "total": 0}


def safari_doc():
    """The macOS Safari fixture with the Safari API surface (standalone, audioSession)."""
    d = copy.deepcopy(json.loads((FIXTURES / "macos_safari_m1.json").read_text()))
    apis = {"user_agent_data": False, "device_memory": False, "battery": False, "network_info": False,
            "web_sql": False, "standalone": True, "audio_session": True, "gpu_webgpu": True, "webrtc": True}  # fmt: skip
    d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) != ("capabilities", "apis")]
    d["observations"].append({"category": "capabilities", "name": "apis", "value": apis,
                              "status": "available", "source": "", "method": "api", "note": ""})  # fmt: skip
    return d


async def live_view(container, live_server, sid):
    """The live view's WebSocket of a running WebKit session: a PNG frame of its page; input goes up."""
    import websockets

    token = (container.settings.data_dir / "cli-token").read_text().strip()
    url = f"ws://{live_server}/api/v1/device-lab/sessions/{sid}/screencast?token={token}"
    async with websockets.connect(url, max_size=None) as ws:
        msgs = [json.loads(await asyncio.wait_for(ws.recv(), 20))]
        while msgs[-1]["type"] != "frame":
            msgs.append(json.loads(await asyncio.wait_for(ws.recv(), 20)))
        await ws.send(json.dumps({"type": "touch", "event": "touchStart", "x": 5, "y": 5}))
    assert msgs[0]["type"] == "started" and msgs[-1]["format"] == "png", [m["type"] for m in msgs]
    assert base64.b64decode(msgs[-1]["data"])[:4] == b"\x89PNG" and msgs[-1]["metadata"]["deviceWidth"] > 0


async def webkit_session(api, container, prof, timeout=120, live_server=None):
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})
    assert r.status_code == 202, r.text
    job = await container.jobs.wait(r.json()["job_id"], timeout=timeout)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert job.status == "succeeded" and s["status"] == "running", (job.error, s["status"], s.get("status_reason"))
    # the interactive runner: an agent reads its page, which has the focus; then the session stops
    script = {"script": "JSON.stringify([document.hasFocus(), document.visibilityState])"}
    e = await api.post(f"/device-lab/sessions/{s['id']}/evaluate", json=script)
    assert e.status_code == 200 and json.loads(e.json()["result"]) == [True, "visible"], e.text
    tap = {"type": "touch", "event": "touchStart", "x": 1, "y": 1}
    assert (await api.post(f"/device-lab/sessions/{s['id']}/input", json=tap)).status_code == 204
    assert (await api.post(f"/device-lab/sessions/{s['id']}/input", json={"type": "evaluate"})).status_code == 422
    shot = await api.get(f"/device-lab/sessions/{s['id']}/screenshot")
    assert shot.status_code == 200 and shot.content[:4] == b"\x89PNG", shot.status_code
    if live_server:
        await live_view(container, live_server, s["id"])
    assert (await api.post(f"/device-lab/sessions/{s['id']}/stop")).json()["status"] == "stopped"
    assert (await api.post(f"/device-lab/sessions/{s['id']}/evaluate", json=script)).status_code == 409  # runner gone
    return s


@needs_page
@pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
async def test_a_webkit_session_whose_network_has_no_route_does_not_start(api, container, monkeypatch):
    """Fail closed: the WebKit engine reaches a profile's network only through the session's TLS route
    (lds.devicelab.tls); without one (here: no 'tls' extra, as in a Python environment without curl_cffi) the session
    does not start, where it used to load its pages from this host's own address."""
    from lds.runtime import tls_proxy

    webkit_or_fail()
    monkeypatch.setattr(tls_proxy, "available", lambda: False)
    monkeypatch.setattr(cgroup, "status", lambda *a: (False, f"{cgroup.NEEDS}: not delegated (test)"))
    net = await api.post("/networks", json={"name": "proxy", "kind": "socks5", "proxy": {"host": "127.0.0.1", "port": 9}})
    assert net.status_code == 201, net.text
    base = (await api.post("/profiles", json={"name": "base", "network_id": net.json()["id"]})).json()
    prof = await lab_profile(api, safari_doc(), configuration_settings={"browser": {"follow_exit": False}})  # unlocated
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"], "base_profile_id": base["id"]})
    assert r.status_code == 202, r.text
    job = await container.jobs.wait(r.json()["job_id"], timeout=300)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    said = f"{job.error} {s.get('status_reason')}"
    assert job.status == "failed" and s["status"] != "running" and "network" in said and "tls" in said, (job.status, said)


@needs_page
@pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
async def test_a_webkit_profile_session_routes_to_the_webkit_backend(api, container, monkeypatch, live_server):
    """A Safari/iOS (WebKit) profile has no live Chromium session: its session runs the WebKit verify on the real
    WebKit engine, then its interactive WebKit runner until it stops, never launching a browser profile."""
    webkit_or_fail()  # the WebKit backend runs only on the patched library
    # no cgroup delegated to LDS here (whatever the scope this test runs in): CPU throttling stays UNSUPPORTED
    monkeypatch.setattr(cgroup, "status", lambda *a: (False, f"{cgroup.NEEDS}: not delegated (test)"))
    # CPU throttling is requested too, and the WebKit runner does not apply it here; the device's languages it does
    # (stock preferred languages). Profile noise goes to the engine (LDS_NOISE_KEY, native/webkit 0006)
    prof = await lab_profile(
        api,
        safari_doc(),
        enabled_adapters={"performance": True},
        performance_settings={"mode": "manual", "cpu_rate": 2},
        configuration_settings={"noise": "profile"},
    )
    quota = cpu_quota.status()[0]  # the session calibrates its quota on the control set first: minutes
    s = await webkit_session(api, container, prof, live_server=live_server, timeout=900 if quota else 120)
    assert s["runtime_version"]["engine"] == "webkit" and s["browser_profile_id"] is None  # no Chromium launched
    rows = {row["parameter"]: row for row in s["validation_report"]["rows"]}
    by = {p: row["result"] for p, row in rows.items()}
    assert all(row["mechanism"] for row in rows.values()), rows  # every row says how
    assert by["capabilities.apis.user_agent_data"] == "APPLIED" and by["platform.user_agent"] == "APPLIED"
    # parameters of the patched WebKitGTK (native/webkit), no script injected: plainly APPLIED
    assert by["capabilities.apis.standalone"] == "APPLIED" and by["cpu.logical_processors"] == "APPLIED"
    assert rows["cpu.logical_processors"]["mechanism"] == "EMULATED (LDS patch)"  # reported; the cores are the host's
    assert rows["capabilities.apis.audio_session"]["mechanism"] == "NATIVE (LDS patch)"
    assert by["capabilities.apis.gpu_webgpu"] == "UNSUPPORTED"  # irreducible on this backend, honest
    plan = {row["parameter"]: row for row in s["profile_doc"]["resolved"]["rows"]}
    noise = rows["fingerprint.noise"]  # passed to the engine; a page cannot tell noise from the device's output
    assert (noise["result"], noise["mechanism"]) == ("INFO", "NATIVE (LDS patch)") and "0006" in noise["reason"], noise
    assert (plan["fingerprint.noise"]["plan"], plan["fingerprint.noise"]["mechanism"]) == ("APPLY", "NATIVE (LDS patch)")
    assert s["profile_doc"]["resolved"]["env"]["noise_seed"] == prof["configuration_settings"]["noise_seed"]
    if quota:  # Windows' job object (or a delegated cgroup): the manual rate's OS quota
        assert plan["cpu_throttling_rate"]["plan"] == "APPLY", plan["cpu_throttling_rate"]
        assert rows["cpu_throttling_rate"]["mechanism"] == engines.CGROUP, rows["cpu_throttling_rate"]
    else:
        for p in ("cpu_throttling_rate",):  # planned, not applied: said so in the plan and the report
            assert by[p] == "UNSUPPORTED" and rows[p]["reason"] == plan[p]["reason"] != "", rows
            assert plan[p]["plan"] == "UNSUPPORTED", plan[p]
        assert rows["cpu_throttling_rate"]["reason"].startswith("lds.service needs Delegate=yes")
    assert (by["browser.languages"], rows["browser.languages"]["mechanism"]) == ("APPLIED", engines.LANGUAGES)
    assert ("calibration" in s["benchmark_results"]) == quota  # measured only where a quota applies
    # nothing in the plan the session showed claims a Chromium mechanism
    webkit_mechanisms = {*engines.MECHANISM.values(), engines.OWN, engines.PREFERENCE, engines.BUILT, engines.ICU,
                         tls.MECHANISM, webrtc.MECHANISM}  # fmt: skip
    assert {r["mechanism"] for r in plan.values() if r["plan"] == "APPLY"} <= webkit_mechanisms
    # the Safari TLS/HTTP2 fingerprint: through the session's LDS TLS proxy with the 'tls' extra (no echo set here:
    # applied, not verified), else UNSUPPORTED saying how to install it
    row = rows[tls.PARAMETER]
    if plan[tls.PARAMETER]["plan"] == "APPLY":
        assert (row["result"], row["mechanism"]) == ("INFO", tls.MECHANISM) and tls.NO_ECHO in row["reason"], row
    else:
        assert row["result"] == "UNSUPPORTED" and "pip install" in row["reason"], row


@needs_page
@pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
@pytest.mark.chromium
@needs_page
@needs_tools
async def test_a_chromium_session_calibrates_the_gpu_process_quota(api, container):
    """With a cgroup delegated to LDS (as lds in systemd-run --scope -p Delegate=yes): the session's GPU
    process runs under its own cpu.max quota, which the session calibrates on the GPU benchmarks until they are as slow
    as a target 10x slower than this host's capture; the report judges the live rate, the cgroup goes with the browser."""
    chromium_or_skip()
    ok, where = cgroup.status()
    if not ok:
        pytest.skip(f"{where}: run as lds in systemd-run --scope -p User=lds -p Delegate=yes (docs/DEVELOPMENT.md)")
    await record_gpu_baseline(container)
    target = weaker_device(10.0, GPU_SET)  # the CPU control set as this host's: no CPU throttling is needed
    perf = {"mode": "relative", "categories": ["cpu", "gpu"]}
    prof = await lab_profile(api, target, enabled_adapters=PERFORMANCE_ONLY, performance_settings=perf)
    s = await session(api, container, prof["id"])
    plan = {row["parameter"]: row for row in s["profile_doc"]["resolved"]["rows"]}["throttling.gpu"]
    assert (plan["plan"], plan["mechanism"], plan["accuracy"]) == ("APPLY", "NATIVE (OS cgroup cpu.max)", "plausible")
    cal, row = s["benchmark_results"]["gpu_calibration"], rows(s)["throttling.gpu"]
    print("GPU quota:", cal["rate"], [round(i["error"], 3) for i in cal["iterations"]], row["result"], row["reason"])
    assert cal["rate"] > 1 and row["observed"]["rate"] == cal["rate"], (cal, row)
    assert row["result"] in ("WITHIN_TOLERANCE", "OUT_OF_TOLERANCE"), row
    assert (row["result"] == "WITHIN_TOLERANCE") == (row["observed"]["error"] <= 0.25), row
    assert cal["iterations"][0]["rate"] == 1 and cal["error"] < cal["iterations"][0]["error"]  # the quota got closer
    status = await control.call(container.browsers.socket_path(s["browser_profile_id"]), "status")
    quota = status["gpu_quota"]
    assert quota["rate"] == cal["rate"] and quota["pids"] and not quota["error"], quota
    await stop(api, s)
    assert not list(Path(where).glob("lds-gpu-*"))  # removed with the browser


async def test_a_webkit_session_throttles_by_a_calibrated_cgroup_quota(api, container):
    """With a cgroup delegated to LDS (as lds in systemd-run --scope -p Delegate=yes): manual x2 on WebKit is a cpu.max
    quota calibrated until the control set runs 2x slower within tolerance, reported with the measured factor and
    labelled as a whole-process quota; a relative target faster than this host is UNSUPPORTED (LDS cannot accelerate)."""
    webkit_or_fail()
    ok, where = cgroup.status()
    if not ok:
        pytest.skip(f"{where}: run as lds in systemd-run --scope -p User=lds -p Delegate=yes (docs/DEVELOPMENT.md)")
    perf = {"mode": "manual", "cpu_rate": 2}
    prof = await lab_profile(api, safari_doc(), enabled_adapters={"performance": True}, performance_settings=perf)
    s = await webkit_session(api, container, prof, timeout=1800)
    plan = {row["parameter"]: row for row in s["profile_doc"]["resolved"]["rows"]}["cpu_throttling_rate"]
    assert (plan["plan"], plan["mechanism"]) == ("APPLY", engines.CGROUP) and s["profile_doc"]["host"]["cpu_quota"]
    row = rows(s)["cpu_throttling_rate"]
    assert (row["result"], row["mechanism"]) == ("WITHIN_TOLERANCE", engines.CGROUP), row
    assert abs(row["observed"]["slowdown"] - 2) / 2 <= 0.25 and engines.QUOTA_NOTE in row["reason"], row
    cal, control_set = s["benchmark_results"]["calibration"], s["benchmark_results"]["control_set"]
    assert cal["status"] == "within_tolerance" and cal["rate"] == row["observed"]["rate"] == control_set["rate"] > 1
    assert set(control_set["rate_1"]) == set(CONTROL_SET) == set(control_set["rate_r"])
    assert not list(Path(where).glob("lds-webkit-*"))  # the run's cgroups are gone
    # the M1 target is faster than this host on most of the control set: nothing to slow down to
    rel = await lab_profile(api, safari_doc(), enabled_adapters={"performance": True},
                            performance_settings={"mode": "relative"})  # fmt: skip
    row = rows(await webkit_session(api, container, rel, timeout=600))["cpu_throttling_rate"]
    assert row["result"] == "UNSUPPORTED" and "accelerate" in row["reason"], row


@needs_page
async def test_profile_noise_without_the_patch_does_not_start(api, container, monkeypatch):
    prof = await lab_profile(api, host_doc())
    cfg = {**prof["configuration_settings"], "noise": "profile"}
    assert (
        await api.patch(f"/device-lab/profiles/{prof['id']}", json={"configuration_settings": cfg})
    ).status_code == 200
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": ["webgl_caps", "webgl_identity"]}

    async def no_noise(build_id=None, probe=False, env=None):  # host_info's signature: a headless start plans again
        return HostInfo("linux", build, True, set())

    monkeypatch.setattr(container.extras["device_lab"], "host_info", no_noise)
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})  # fail closed, as a browser profile
    assert r.status_code == 422 and r.json()["code"] == "noise_unsupported", r.text
    assert (await api.get("/device-lab/sessions")).json()["total"] == 0


@needs_page
async def test_gpu_identity_without_the_patch_does_not_start(api, container, monkeypatch):
    prof = await lab_profile(api, host_doc())
    cfg = prof["configuration_settings"]
    cfg = {**cfg, "webgl": {**cfg["webgl"], "identity": "masked"}}
    assert (
        await api.patch(f"/device-lab/profiles/{prof['id']}", json={"configuration_settings": cfg})
    ).status_code == 200
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": ["webgl_caps", "profile_noise"]}

    async def no_identity(build_id=None, probe=False, env=None):
        return HostInfo("linux", build, True, set())

    monkeypatch.setattr(container.extras["device_lab"], "host_info", no_identity)
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})  # fail closed, as noise
    assert r.status_code == 422 and r.json()["code"] == "webgl_identity_unsupported", r.text
    assert (await api.get("/device-lab/sessions")).json()["total"] == 0


@needs_page
@pytest.mark.parametrize("keep", [False, True])
async def test_a_failed_start_is_reported_and_cleaned_up(api, container, monkeypatch, keep):
    async def refuse(profile_id, actor="system", *, wait=False):
        raise LdsError("no_browser", "no Chromium build available")

    monkeypatch.setattr(container.browsers, "request_start", refuse)
    prof = await lab_profile(api, host_doc())
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"], "keep_browser_profile": keep})
    job = await container.jobs.wait(r.json()["job_id"], timeout=60)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert job.status == "failed" and job.error["code"] == "no_browser"
    assert s["status"] == "failed" and s["status_reason"] == "no_browser: no Chromium build available" and s["end_time"]
    left = (await api.get("/profiles", params={"group": "device-lab"})).json()["items"]
    assert [p["id"] for p in left] == ([s["browser_profile_id"]] if keep else []) and (
        s["browser_profile_id"] is None
    ) != keep
    # as the captured Chrome, not the new-profile default (block)
    assert all(p["storage"]["third_party_cookies"] == "allow" for p in left)
    assert (await api.post(f"/device-lab/sessions/{s['id']}/stop")).json()["status"] == "failed"
    assert (await api.post(f"/device-lab/sessions/{s['id']}/verify")).status_code == 409


async def test_sessions_left_running_by_a_restart_are_stopped(api, container, monkeypatch):
    """They end with the network namespace a WebKit session's TLS proxy may have left in lds-helper, best
    effort: a WireGuard or OpenVPN client left there would fight the base profile's tunnel over the same key."""
    released: list[str] = []

    class Iso:
        async def release(self, sid):
            released.append(sid)
            if len(released) == 1:
                raise LdsError("helper_unavailable", "lds-helper is not reachable")

    monkeypatch.setitem(container.extras, "isolation", Iso())
    browser_profile = (await api.post("/profiles", json={"name": "Lab · x · 1", "group_name": "device-lab"})).json()
    async with container.db.session() as s:
        running = LabSession(status="running", browser_profile_id=browser_profile["id"])
        starting = LabSession(status="starting")
        s.add_all([running, starting])
        await s.commit()
    await container.extras["device_lab"].sessions.recover()
    lab = container.extras["device_lab"].sessions
    a, b = await lab.get(running.id), await lab.get(starting.id)
    assert a.status == b.status == "stopped" and a.end_time and "not running" in a.status_reason
    assert "starting" in b.status_reason and sorted(released) == sorted([a.id, b.id])
    assert a.browser_profile_id is None and (await api.get(f"/profiles/{browser_profile['id']}")).status_code == 404


# ---- a fake runtime (no browser) ------------------------------------------------------------------------------------
class FakeRuntime:
    """A session browser's runtime without a browser: 'devicelab.run' answers the host's capture with the control
    set slowed linearly by the live rate. `fail(error, after=n)` raises `error` from the run after n more runs."""

    def __init__(self, monkeypatch, c, start=None):
        self.rate, self.runs, self.error, self.after = 1.0, 0, None, 0
        self.tabs: set[str] = set()  # the WebGL probe's open tabs

        async def request_start(profile_id, actor="system", *, wait=False):
            self.rate = (await c.profiles.get(profile_id)).environment.get("cpu_throttling_rate") or 1.0  # at launch
            return await c.profiles.set_status(profile_id, "RUNNING", force=True)

        async def stop(profile_id, actor="system", *, wait=True, timeout=30):
            p = await c.profiles.get(profile_id)
            return p if p.status != "RUNNING" else await c.profiles.set_status(profile_id, "STOPPED", force=True)

        monkeypatch.setattr(c.browsers, "request_start", start or request_start)
        monkeypatch.setattr(c.browsers, "stop", stop)
        monkeypatch.setattr("lds.devicelab.sessions.control", SimpleNamespace(call=self.call))

    def fail(self, error, after=0):
        self.error, self.after = error, after

    async def call(self, sock, method, params=None, timeout=None):
        live = self.rate if self.rate > 1 else None
        if method == "status":
            return {"emulation": {"cpu_throttling_rate": live}, "pages": [{"id": t} for t in sorted(self.tabs)]}
        if method == "emulation.update":
            self.rate = params["cpu_throttling_rate"] or 1.0
            return {"applied": ["cpu_throttling_rate"]}
        if method == "open_url":
            self.tabs.add(f"t{len(self.tabs)}")
            return {"target_id": f"t{len(self.tabs) - 1}"}
        if method == "evaluate":  # the host's WebGL (capture-host.json): nothing restricted, a correct render
            assert params["target_id"] in self.tabs and "texImage2D" in params["expression"]
            return {
                "webgl2": {"canvas": True, "offscreen": True, "worker": True},
                "texture": {},
                "render": {"pixel": [255, 128, 64, 255], "gl_error": 0},
            }
        if method == "cdp":
            assert params["method"] == "Target.closeTarget"
            self.tabs.discard(params["params"]["targetId"])
            return {}
        assert method == "devicelab.run"
        self.runs += 1
        if self.error is not None:
            if self.after == 0:
                error, self.error = self.error, None
                raise error
            self.after -= 1
        doc = host_doc()
        for b in doc["benchmarks"]:
            if b["name"] in CONTROL_SET:
                b["stats"]["median"] *= self.rate
        return {"doc": doc, "emulation": {"cpu_throttling_rate": live}, "browser": {}, "fontconfig": None}


async def until(check, timeout=10.0):
    end = time.monotonic() + timeout
    while not await check():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.05)


async def started(api, c, profile_id):
    r = await api.post("/device-lab/sessions", json={"profile_id": profile_id})
    assert r.status_code == 202, r.text
    job = await c.jobs.wait(r.json()["job_id"], timeout=60)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert job.status == "succeeded" and s["status"] == "running", (job.error, s["status_reason"])
    assert s["application_results"]["job_id"] == r.json()["job_id"]
    return s


@needs_page
async def test_calibration_with_a_fake_runtime(api, container, monkeypatch):
    rt = FakeRuntime(monkeypatch, container)
    prof = await lab_profile(
        api, weaker_device(), enabled_adapters={"performance": True}, performance_settings={"mode": "relative"}
    )
    s = await started(api, container, prof["id"])
    cal, perf = s["benchmark_results"]["calibration"], rows(s)["cpu_throttling_rate"]
    assert cal["status"] == "within_tolerance" and cal["rate"] == rt.rate == 3.0, cal
    assert perf["result"] == "WITHIN_TOLERANCE" and perf["requested"] == 1.0 and perf["observed"]["rate"] == 3.0
    assert rows(s)["gpu.webgl.render_check"]["result"] == "APPLIED" and s["application_results"]["webgl_probe"]
    caps = "webgl_caps" in (await container.extras["device_lab"].host_info()).features  # verified on this host
    webgl2 = rows(s)["gpu.webgl2.available"]["result"]
    assert webgl2 == ("MISMATCH" if caps else "UNSUPPORTED") and not rt.tabs  # the probe's tab is closed
    url = f"/device-lab/sessions/{s['id']}"

    # refusals
    assert (await api.post(f"{url}/calibrate", json={"target_snapshot_id": "nope"})).status_code == 404
    bare = copy.deepcopy(host_doc())
    bare["benchmarks"] = []
    bare_id = (await api.post("/device-lab/snapshots", json={"doc": bare})).json()["id"]
    r = await api.post(f"{url}/calibrate", json={"target_snapshot_id": bare_id})
    assert r.status_code == 422 and r.json()["code"] == "no_control_set", r.text
    async with container.extras["device_lab"].sessions._measuring:  # another session is being measured
        assert (await api.post(f"{url}/verify")).status_code == 409

    # a runtime failure is the API's 502 with its code; the live rate is the session's again
    rt.fail(LdsError("diagnostics_timeout", "the diagnostics page did not report back", status=502))
    r = await api.post(f"{url}/verify")
    assert r.status_code == 502 and r.json()["code"] == "diagnostics_timeout", r.text
    rt.fail(LdsError("page_failed", "the page failed: boom", status=502), after=1)  # the scan passes, rate 1 fails
    r = await api.post(f"{url}/verify")
    assert r.status_code == 502 and r.json()["code"] == "page_failed" and rt.rate == 3.0, r.text
    rt.fail(LdsError("page_failed", "the page failed: boom", status=502), after=1)  # inside the calibration
    job = await container.jobs.wait((await api.post(f"{url}/calibrate", json={})).json()["job_id"])
    assert job.status == "failed" and job.error["code"] == "page_failed" and rt.rate == 3.0

    # saved to the profile: relative stays relative, the version goes up, audited
    job = await container.jobs.wait(
        (await api.post(f"{url}/calibrate", json={"save_to_profile": True})).json()["job_id"]
    )
    assert job.status == "succeeded", job.error
    saved = (await api.get(f"/device-lab/profiles/{prof['id']}")).json()
    assert (
        saved["profile_version"] == prof["profile_version"] + 1 and saved["performance_settings"]["mode"] == "relative"
    )
    assert saved["performance_settings"]["calibration"]["rate"] == saved["performance_settings"]["cpu_rate"] == 3.0
    history = (await api.get(f"/device-lab/profiles/{prof['id']}/history")).json()["items"]
    assert history[0]["action"] == "device_lab.profile.update"

    await stop(api, s)
    assert (await api.post(f"{url}/calibrate", json={})).status_code == 409


@needs_page
@pytest.mark.parametrize("performance", [{"mode": "manual", "cpu_rate": 3}, {"mode": "off"}])
async def test_only_relative_throttling_calibrates(api, container, monkeypatch, performance):
    rt = FakeRuntime(monkeypatch, container)
    prof = await lab_profile(api, host_doc(), enabled_adapters=PERFORMANCE_ONLY, performance_settings=performance)
    s = await started(api, container, prof["id"])
    r = await api.post(f"/device-lab/sessions/{s['id']}/calibrate", json={})
    assert r.status_code == 409 and rt.rate == performance.get("cpu_rate", 1.0), r.text
    await stop(api, s)


@needs_page
async def test_a_session_ends_with_its_browser_profile(api, container, monkeypatch):
    FakeRuntime(monkeypatch, container)
    s = await started(api, container, (await lab_profile(api, host_doc(), enabled_adapters=PERFORMANCE_ONLY))["id"])
    await container.profiles.set_status(s["browser_profile_id"], "CRASHED", "browser exited with code 11", force=True)
    lab = container.extras["device_lab"].sessions
    await until(lambda: _status(lab, s["id"], "stopped"))
    # the status moves first (one conditional UPDATE), the browser profile goes right after it
    await until(lambda: _profile_gone(lab, s["id"]))
    row = await lab.get(s["id"])
    assert row.status_reason == "the browser profile is CRASHED: browser exited with code 11" and row.end_time
    assert row.browser_profile_id is None and (await api.get(f"/profiles/{s['browser_profile_id']}")).status_code == 404


@needs_page
async def test_a_browser_that_crashes_during_the_start_is_named_in_the_error(api, container, monkeypatch):
    """The runtime only closes its socket; Chromium's exit code reaches the browser profile a moment later."""
    rt = FakeRuntime(monkeypatch, container)

    async def crash(sock, method, params=None, timeout=None):
        if method != "devicelab.run":
            return await rt.call(sock, method, params, timeout)
        pid = (await api.get("/profiles")).json()["items"][0]["id"]
        change = container.profiles.set_status(pid, "CRASHED", "Chromium exited with code -11", force=True)
        later.append(asyncio.get_running_loop().call_later(0.3, lambda: later.append(asyncio.ensure_future(change))))
        raise LdsError("runtime_unreachable", f"runtime closed the socket during {method}", status=503)

    later: list = []
    monkeypatch.setattr("lds.devicelab.sessions.control", SimpleNamespace(call=crash))
    prof = await lab_profile(api, host_doc(), enabled_adapters=PERFORMANCE_ONLY)
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})
    job = await container.jobs.wait(r.json()["job_id"], timeout=60)
    says = "runtime closed the socket during devicelab.run; the browser profile is CRASHED: Chromium exited with code -11"
    assert job.status == "failed" and job.error["code"] == "runtime_unreachable" and job.error["message"] == says
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert s["status"] == "failed" and s["status_reason"] == f"runtime_unreachable: {says}"


async def _status(lab, session_id, status):
    return (await lab.get(session_id)).status == status


async def _profile_gone(lab, session_id):
    return (await lab.get(session_id)).browser_profile_id is None


@needs_page
async def test_a_queued_start_can_be_stopped_or_cancelled(api, container):
    prof = await lab_profile(api, host_doc())
    await container.jobs.stop()  # every worker busy: start jobs stay queued
    a = (await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})).json()
    r = await api.post(f"/device-lab/sessions/{a['id']}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopped" and r.json()["end_time"], r.text
    assert (await container.jobs.get(a["job_id"])).status == "cancelled"
    b = (await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})).json()
    assert (await api.post(f"/jobs/{b['job_id']}/cancel")).json()["status"] == "cancelled"
    lab = container.extras["device_lab"].sessions
    await until(lambda: _status(lab, b["id"], "failed"))
    assert (await lab.get(b["id"])).status_reason == "the start was cancelled"
    for sid in (a["id"], b["id"]):
        assert (await api.delete(f"/device-lab/sessions/{sid}")).status_code == 200


@needs_page
async def test_restarts_during_a_start(settings, monkeypatch):
    """A start job queued at a restart runs after it; a start interrupted by a graceful stop does not slow the stop
    and is ended after the restart, its browser profile deleted, like an ended session's leftover profile."""

    def client(c):
        token = (settings.data_dir / "cli-token").read_text().strip()
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c, manage_lifecycle=False)),
            base_url="http://127.0.0.1:8765/api/v1",
            headers={"Authorization": f"Bearer {token}"},
        )

    c = Container(settings)
    await c.start()
    async with client(c) as api:
        prof = await lab_profile(api, host_doc())
        await c.jobs.stop()
        queued = (await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})).json()
    await c.stop()

    c = Container(settings)
    hold = asyncio.Event()

    async def hang(profile_id, actor="system", *, wait=False):
        await hold.wait()

    FakeRuntime(monkeypatch, c)
    await c.start()
    async with client(c) as api:
        job = await c.jobs.wait(queued["job_id"], timeout=60)
        s = (await api.get(f"/device-lab/sessions/{queued['id']}")).json()
        assert job.status == "succeeded" and s["status"] == "running", (job.error, s["status_reason"])
        await stop(api, s)
        monkeypatch.setattr(c.browsers, "request_start", hang)
        hung = (await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})).json()
        await until(lambda: _job_message(c, hung["job_id"], "starting the browser"))
        leftover = (await api.post("/profiles", json={"name": "Lab · old · 1", "group_name": "device-lab"})).json()
        async with c.db.session() as db:
            db.add(LabSession(status="failed", browser_profile_id=leftover["id"]))
            await db.commit()
    t = time.monotonic()
    await c.stop()
    assert time.monotonic() - t < 10

    c = Container(settings)
    FakeRuntime(monkeypatch, c)
    await c.start()
    try:
        async with client(c) as api:
            s = (await api.get(f"/device-lab/sessions/{hung['id']}")).json()
            assert s["status"] == "stopped" and s["status_reason"] == "LDS restarted while the session was starting"
            left = (await api.get("/profiles", params={"group": "device-lab"})).json()["items"]
            assert left == [] and s["browser_profile_id"] is None
    finally:
        await c.stop()
        shutil.rmtree(run_dir(settings.data_dir), ignore_errors=True)


async def _job_message(c, job_id, message):
    return (await c.jobs.get(job_id)).message == message


async def test_host_webgl_baseline_survives_a_restart(container):
    from lds.runtime.browser.gpu import Baselines

    seen = {"webgl.extensions": ["ANGLE_instanced_arrays"], "webgl.limits": {"MAX_TEXTURE_SIZE": 8192}}
    container.extras["device_lab"].set_webgl_host("build-1", seen)
    assert Baselines(container.settings.data_dir).data == {"build-1": seen}  # a restart reads it back from disk
    probe = {"gpu.hardware": False, "gpu.unmasked_renderer": None}
    container.browsers.gpu.update("build-1", probe)  # the registration probe merges its keys, so does a verify run
    container.extras["device_lab"].set_webgl_host("build-1", seen)
    assert Baselines(container.settings.data_dir).get("build-1") == seen | probe
