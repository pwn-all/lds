"""GPU identity masked as the generalised bucket of this machine's GPU (gpu_buckets.json: strings,
GPUAdapterInfo, WebGL limits and extensions by lowering), WebGL auto (the host GPU, SwiftShader without one, where
pages read the software bucket, not SwiftShader) and the probe at build registration that tells them apart."""

import asyncio
import base64
import importlib.util
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import PLS_REPORTED, SAMPLE_FORMATS, WebGLCaps, WebGLIdentity
from lds.schemas.environment import BrowserEnvironmentConfig as Env
from lds.services.consistency import validate
from tests.conftest import schema_env, stand_in
from tests.unit.test_profile_noise_config import _fake_build, ctx, switch

NVIDIA_GL = "ANGLE (NVIDIA Corporation, NVIDIA GeForce RTX 3080 Ti/PCIe/SSE2, OpenGL 4.6.0)"
NO_GPU = {"gpu.hardware": False, "gpu.unmasked_vendor": None, "gpu.unmasked_renderer": None}
AMPERE = {
    "gpu.hardware": True,
    "gpu.unmasked_vendor": "Google Inc. (NVIDIA Corporation)",
    "gpu.unmasked_renderer": NVIDIA_GL,
}
MAXWELL = {
    "gpu.hardware": True,
    "gpu.unmasked_renderer": "ANGLE (NVIDIA Corporation, NVIDIA GeForce GTX 980/PCIe/SSE2, OpenGL 4.6.0)",
}
MASKED = {"webgl_identity": {"mode": "masked"}}  # what every masked profile stores, new or old
ALL = ["webgl_identity", "webgpu_adapter_masked", "webgl_caps"]


def identity(flags):
    raw = switch(flags, "lds-webgl-identity")
    return raw and json.loads(base64.b64decode(raw))


def caps(flags):
    raw = switch(flags, "lds-webgl-caps")
    return raw and json.loads(base64.b64decode(raw))


def test_every_bucket_names_its_own_strings_in_angles_format_with_its_class_caps():
    t = gpu.table()
    assert len({b["id"] for b in t["buckets"]}) == len(t["buckets"])
    for b in t["buckets"]:
        assert set(b["webgpu"]) == {"vendor", "architecture"}  # Chrome reports device and description empty
        assert b["limits"] == b["webgpu"]["vendor"] and gpu.bucket_caps(b).webgl2  # the schema takes them
        for backend in ("opengl", "vulkan"):
            vendor, renderer = b[backend]
            # patch 0006 takes it (1..256 printable characters); ANGLE drops commas inside its three parts
            WebGLIdentity(mode="masked", unmasked_vendor=vendor, unmasked_renderer=renderer, webgpu=b["webgpu"])
            assert vendor.startswith("Google Inc. (") and renderer.startswith("ANGLE (") and renderer.count(",") == 2
            assert ("Vulkan " in renderer) == (backend == "vulkan") and not gpu.is_software(renderer)
            got, why = gpu.bucket_for("gpu", {"gpu.hardware": True, "gpu.unmasked_renderer": renderer})
            assert got and (got["id"], got["strings"]) == (b["id"], [vendor, renderer]), (b["id"], backend, why)
    # pages never read SwiftShader: the software bucket reports an integrated GPU on Vulkan, the backend it is
    soft = t["software"]
    assert not gpu.is_software(soft["strings"][1]) and "Vulkan " in soft["strings"][1]
    assert soft["strings"][1].count(",") == 2 and gpu.is_software("ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device")
    ext = t["extensions"]
    for names in (ext["ext1"], ext["ext2"]):  # Chrome offers both; an allow-list without them would hide them
        assert {"WEBGL_debug_renderer_info", "WEBGL_debug_shaders"} <= set(names)
        assert not any("_etc" in n or "_astc" in n for n in names)  # desktop classes: no mobile formats
    lim = t["limits"]
    # the lowest of each class; the software bucket is the Intel GPU it reports, within SwiftShader's raised limits
    assert lim["nvidia"]["MAX_TEXTURE_SIZE"] > lim["intel"]["MAX_TEXTURE_SIZE"] and soft["limits"] == "intel"
    raised = gpu.merge_limits(t["swiftshader_limits"]["webgl.limits"], t["swiftshader_limits"]["webgl2.limits"])
    assert all(raised[k] >= v for k, v in lim["intel"].items()), (lim["intel"], raised)
    assert gpu.raises_limits(gpu.bucket_caps(soft))  # SwiftShader's stock 8192 is below: the launch raises them


@pytest.mark.parametrize(
    ("renderer", "bucket", "backend"),
    [
        (NVIDIA_GL, "nvidia-ampere", "opengl"),
        ("ANGLE (NVIDIA Corporation, Quadro RTX 4000/PCIe/SSE2, OpenGL 4.6.0)", "nvidia-turing", "opengl"),
        (
            "ANGLE (NVIDIA Corporation, NVIDIA RTX 4000 Ada Generation/PCIe/SSE2, OpenGL 4.6.0)",
            "nvidia-lovelace",
            "opengl",
        ),
        (
            "ANGLE (NVIDIA, Vulkan 1.3.280 (NVIDIA NVIDIA GeForce GTX 1080 (0x00001B80)), NVIDIA)",
            "nvidia-pascal",
            "vulkan",
        ),
        ("ANGLE (Intel, Mesa Intel(R) UHD Graphics 630 (CFL GT2), OpenGL 4.6)", "intel-gen9", "opengl"),
        (
            "ANGLE (Intel, Vulkan 1.3.289 (Intel(R) Graphics (ADL GT2) (0x000046A6)), Intel open-source Mesa driver)",
            "intel-gen12lp",
            "vulkan",
        ),
        ("ANGLE (AMD, AMD Radeon RX 6700 XT (radeonsi navi22 LLVM 15.0.7), OpenGL 4.6)", "amd-rdna2", "opengl"),
        ("ANGLE (AMD, AMD Radeon 780M (radeonsi phoenix LLVM 17.0.6), OpenGL 4.6)", "amd-rdna3", "opengl"),
    ],
)
def test_a_host_gpu_gets_the_bucket_of_its_vendor_and_generation_on_its_own_backend(
    renderer, bucket, backend, linux_gpu_host
):
    got, _ = gpu.bucket_for("gpu", {"gpu.hardware": True, "gpu.unmasked_renderer": renderer})
    assert got["id"] == bucket and got["strings"] == got[backend]
    env = gpu.resolve(Env(**MASKED), {"gpu.hardware": True, "gpu.unmasked_renderer": renderer})
    assert env.webgl == "gpu" and env.webgl_identity.unmasked_renderer == got[backend][1]
    assert env.webgl_caps == gpu.bucket_caps(got)  # the class's limits and extensions, the same on every member


def test_what_has_no_bucket_says_why():
    for baseline, why in (
        (None, "not been checked"),
        (MAXWELL, "in no bucket"),  # Maxwell: no bucket (yet)
        (
            {
                "gpu.hardware": True,
                "gpu.unmasked_renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)",
            },
            "in no bucket",
        ),  # no Metal strings: LDS has not run on macOS
    ):
        got, reason = gpu.bucket_for("gpu", baseline)
        assert got is None and why in reason, reason
    assert gpu.bucket_for("disabled", AMPERE) == (None, "WebGL is off")
    assert gpu.bucket_for("swiftshader", AMPERE)[0]["id"] == "software"  # SwiftShader renders, whatever the host has
    # "gpu" without a GPU: no WebGL headed, Chromium's own SwiftShader headless; either way never SwiftShader's strings
    assert gpu.bucket_for("gpu", NO_GPU)[0]["id"] == "software"


def test_swiftshader_reference_has_eight_draw_buffers_and_pixel_local_storage_planes():
    """The stock and raised references used for planning agree on the shared attachment count."""
    for key, features in (("swiftshader", []), ("swiftshader_limits", ["swiftshader_limits"])):
        reference, table = gpu.swiftshader_caps(features), gpu.table()[key]
        for limits in ("webgl.limits", "webgl2.limits"):
            for name in ("MAX_DRAW_BUFFERS", "MAX_COLOR_ATTACHMENTS"):
                assert reference[limits][name] == table[limits][name] == 8, (key, limits, name)
        params = reference["webgl.extension_parameters"]
        pls = "webgl2.WEBGL_shader_pixel_local_storage."
        assert params[pls + "MAX_PIXEL_LOCAL_STORAGE_PLANES_WEBGL"] == 8
        assert params[pls + "MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL"] == 8


def test_webgl_auto_uses_swiftshader_only_where_no_gpu_renders_webgl():
    assert Env().webgl == "auto"  # every profile; stored "gpu" profiles are migrated
    assert gpu.webgl_backend("auto", NO_GPU) == "swiftshader"
    assert gpu.webgl_backend("auto", AMPERE) == "gpu"
    assert gpu.webgl_backend("auto", None) == "gpu"  # not checked yet: the host GPU, Chromium's own fallback
    for explicit in ("gpu", "swiftshader", "disabled"):
        assert gpu.webgl_backend(explicit, NO_GPU) == explicit
    flags = emulation.chromium_flags(gpu.resolve(Env(), NO_GPU))
    assert {"--use-angle=swiftshader", "--enable-unsafe-swiftshader"} <= set(flags)
    # pages and 2D canvases too: Ganesh on ANGLE, not Graphite over the host's GPU (Windows', macOS' default)
    assert any(f.startswith("--disable-features=") and "SkiaGraphite" in f.split("=", 1)[1].split(",") for f in flags)
    for baseline in (AMPERE, None):
        own = emulation.chromium_flags(gpu.resolve(Env(), baseline))
        assert not any(f.startswith("--use-angle") or "SkiaGraphite" in f for f in own)
        # the host's GPU, and SwiftShader only where Chromium cannot use one: from 159 an opt-in, without it a page
        # on a host without a usable GPU gets no WebGL context at all
        assert "--enable-unsafe-swiftshader" in own
    assert "--enable-unsafe-swiftshader" in emulation.chromium_flags(gpu.resolve(Env(webgl="gpu"), NO_GPU))
    assert "--enable-unsafe-swiftshader" not in emulation.chromium_flags(gpu.resolve(Env(webgl="disabled"), None))


def test_the_bucket_reaches_patches_0005_and_0006_only_with_what_the_build_lists(linux_gpu_host):
    env = gpu.resolve(Env(**MASKED), AMPERE)
    want = {
        "unmasked_vendor": "Google Inc. (NVIDIA Corporation)",
        "unmasked_renderer": "ANGLE (NVIDIA Corporation, NVIDIA GeForce RTX 3060/PCIe/SSE2, OpenGL 4.6.0)",
        "webgpu": {"vendor": "nvidia", "architecture": "ampere"},
    }
    flags = emulation.native_flags(env, frozenset(ALL))
    assert identity(flags) == want and "--lds-webgpu-masked" not in flags  # the bucket's GPUAdapterInfo, not empty
    t = gpu.table()
    assert caps(flags) == {"webgl2": True, **t["extensions"], "limits": t["limits"]["nvidia"]}
    assert not caps(emulation.native_flags(env, frozenset(["webgl_identity"])))  # no patch 0005: no switch
    flags = emulation.native_flags(env, frozenset([*ALL, "webgl_identity_debug_shaders", "webgl_identity_caveat"]))
    assert identity(flags) == {**want, "debug_shaders": True}  # a GPU renders: failIfMajorPerformanceCaveat is stock

    # SwiftShader renders: pages read the software bucket; the caveat key only where the build takes it
    soft = gpu.resolve(Env(**MASKED), NO_GPU)
    vendor, renderer = t["software"]["strings"]
    assert soft.webgl == "swiftshader" and soft.webgl_identity.unmasked_renderer == renderer
    got = identity(emulation.native_flags(soft, frozenset(ALL)))
    assert got == {"unmasked_vendor": vendor, "unmasked_renderer": renderer, "webgpu": t["software"]["webgpu"]}
    got = identity(emulation.native_flags(soft, frozenset([*ALL, "webgl_identity_caveat"])))
    assert got["performance_caveat"] is False
    device = Env(webgl="swiftshader", webgl_identity={"mode": "device", "unmasked_renderer": "ANGLE (X, Y, Z)"})
    assert identity(emulation.native_flags(device, frozenset(["webgl_identity", "webgl_identity_caveat"]))) == {
        "unmasked_renderer": "ANGLE (X, Y, Z)",
        "performance_caveat": False,
    }
    host = Env(webgl="swiftshader")  # host identity: honest SwiftShader, nothing passed
    assert not identity(emulation.native_flags(host, frozenset(["webgl_identity", "webgl_identity_caveat"])))

    # not checked yet, or a GPU in no bucket: WEBGL_debug_renderer_info removed, GPUAdapterInfo empty, no caps
    for baseline in (None, MAXWELL):
        env = gpu.resolve(Env(**MASKED), baseline)
        flags = emulation.native_flags(env, frozenset(ALL))
        assert identity(flags) == {"masked": True} and "--lds-webgpu-masked" in flags and not caps(flags)


def test_the_bucket_only_lowers_a_profiles_own_caps():
    bucket = gpu.bucket_caps(gpu.bucket_for("gpu", AMPERE)[0])
    assert gpu.lower(None, bucket) == bucket
    own = WebGLCaps(webgl2=False, ext1=["OES_texture_float"], limits={"MAX_TEXTURE_SIZE": 4096})
    got = gpu.lower(own, bucket)
    # a captured device's allow-list and WebGL2 off stay; limits take the lower of the two, the rest the bucket's
    assert (got.webgl2, got.ext1, got.ext2) == (False, ["OES_texture_float"], bucket.ext2)
    assert got.limits == {**bucket.limits, "MAX_TEXTURE_SIZE": 4096}
    high = gpu.lower(WebGLCaps(limits={"MAX_TEXTURE_SIZE": 65536}), bucket)
    assert high.limits["MAX_TEXTURE_SIZE"] == bucket.limits["MAX_TEXTURE_SIZE"]  # never above the bucket


APPLE_HOST = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M5 Pro, "
              "Unspecified Version)"}  # fmt: skip
MAC_MASKED = {"platform": "MacIntel", **MASKED}


def test_a_mac_profile_reports_the_apple_bucket_whatever_renders(linux_gpu_host):
    """Chrome on a Mac always offers WEBGL_debug_renderer_info, with ANGLE Metal's strings: a masked Mac profile reads
    the Apple bucket (MacBook Air M4 captures) on the Mac's GPU, on SwiftShader and on another host's GPU,
    never Intel Mesa's; WEBGL_debug_shaders is Metal's own, patch 0026's MSL elsewhere, else not offered."""
    apple, (vendor, renderer) = gpu.table()["apple"], gpu.table()["apple"]["strings"]
    assert (vendor, renderer) == ("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)")
    assert gpu.shader_output(renderer) == "msl:apple" and apple["webgpu"] == {"vendor": "apple", "architecture": "metal-3"}
    caps = gpu.bucket_caps(apple)  # its own allow-list: an Apple GPU's ASTC, ETC and PVRTC formats too
    assert {"WEBGL_compressed_texture_astc", "WEBGL_debug_renderer_info", "WEBGL_debug_shaders"} <= set(caps.ext1)
    assert gpu.mac_profile(Env(**MAC_MASKED)) and not gpu.mac_profile(Env(**MASKED))  # this host is Linux
    for webgl, baseline in (("gpu", APPLE_HOST), ("gpu", AMPERE), ("gpu", None), ("swiftshader", APPLE_HOST)):
        assert gpu.bucket_for(webgl, baseline, "macos") == (apple, "")
    assert gpu.bucket_for("gpu", APPLE_HOST)[0] is None  # another platform's profile: no Linux bucket for Metal
    assert gpu.bucket_for("disabled", APPLE_HOST, "macos") == (None, "WebGL is off")

    def launch(baseline, features):
        env = gpu.resolve(Env(**MAC_MASKED), baseline, features)
        return env, emulation.native_flags(env, frozenset(features))

    debug = [*ALL, "webgl_identity_debug_shaders"]
    gpu.sys.platform = "darwin"  # on a Mac: its own GPU, Metal translates (another host's: SwiftShader, two modes)
    env, flags = launch(APPLE_HOST, debug)
    gpu.sys.platform = "linux"
    assert env.webgl == "gpu" and (env.webgl_identity.unmasked_vendor, env.webgl_identity.unmasked_renderer) == (
        vendor, renderer)  # fmt: skip
    assert env.webgl_identity.webgpu.model_dump(exclude_none=True) == apple["webgpu"] and env.webgl_caps == caps
    assert identity(flags)["debug_shaders"] is True and not any("shader-output" in f for f in flags)
    env, flags = launch(NO_GPU, [*debug, "angle_shader_output"])  # SwiftShader: patch 0026's MSL
    assert env.webgl == "swiftshader" and env.webgl_identity.unmasked_renderer == renderer
    assert "--lds-angle-shader-output=msl:apple" in flags and identity(flags)["debug_shaders"] is True
    stock = gpu.merge_limits(*(gpu.table()["swiftshader"][f"{c}.limits"] for c in ("webgl", "webgl2")))
    assert env.webgl_caps.limits["MAX_TEXTURE_SIZE"] == min(16384, stock["MAX_TEXTURE_SIZE"])  # what it can show
    for baseline in (NO_GPU, AMPERE):  # no patch 0026: SPIR-V or GLSL would name the backend that renders
        env, flags = launch(baseline, debug)
        assert "WEBGL_debug_shaders" not in [*env.webgl_caps.ext1, *env.webgl_caps.ext2]
        assert env.webgl_identity.unmasked_renderer == renderer and not any("shader-output" in f for f in flags)


def codes(report, level):
    return {i["code"] for i in report.issues if i["level"] == level}


def issue(report, code):
    return next(i for i in report.issues if i["code"] == code)


def test_validation_rows_say_what_pages_get(linux_gpu_host):
    r = validate(Env(**MASKED), ctx(ALL, gpu_baseline=AMPERE))
    assert r.params["webgl_identity"] == "EMULATED (LDS patch)" and "webgl_identity_bucket" in codes(r, "info")
    row = issue(r, "webgl_identity_bucket")["message"]
    assert "NVIDIA GeForce RTX 3060" in row and "NVIDIA Ampere" in row and "applied by lowering" in row
    assert "Rendering and shader precision stay this machine's GPU" in row
    assert "webgl_debug_shaders_hidden" in codes(r, "warning")
    r = validate(Env(**MASKED), ctx([*ALL, "webgl_identity_debug_shaders"], gpu_baseline=AMPERE))
    assert "webgl_debug_shaders_hidden" not in codes(r, "warning")
    r = validate(Env(**MASKED), ctx(["webgl_identity"], gpu_baseline=AMPERE))  # no patch 0005
    assert "webgl_bucket_caps_unsupported" in codes(r, "warning")

    r = validate(Env(**MASKED), ctx(ALL, gpu_baseline=NO_GPU))
    assert r.params["webgl_identity"] == "EMULATED (LDS patch)"
    row = issue(r, "webgl_identity_bucket")["message"]
    assert "Intel" in row and "SwiftShader" not in row.split(".")[0] and "This is software rendering" in row
    assert "failIfMajorPerformanceCaveat" not in row  # without webgl_identity_caveat the caveat stays stock
    caveat = validate(Env(**MASKED), ctx([*ALL, "webgl_identity_caveat"], gpu_baseline=NO_GPU))
    assert "failIfMajorPerformanceCaveat succeeds" in issue(caveat, "webgl_identity_bucket")["message"]
    swift = issue(r, "webgl_swiftshader")
    # not the user's choice: an info that still says software rendering and names the trade-off; chosen: a warning
    assert swift["level"] == "info" and swift["message"].startswith("software rendering")
    assert "lowers security" in swift["message"] and "WebGL auto" in swift["message"]
    assert "webgl_swiftshader" in codes(validate(Env(webgl="swiftshader"), ctx([], gpu_baseline=AMPERE)), "warning")
    device = {"mode": "device", "unmasked_renderer": "ANGLE (X, Y, Z)"}
    r = validate(Env(webgl_identity=device), ctx(ALL, gpu_baseline=NO_GPU))
    assert "SwiftShader's (software rendering)" in issue(r, "webgl_identity_reported")["message"]
    r = validate(Env(webgl_identity=device), ctx([*ALL, "webgl_identity_caveat"], gpu_baseline=NO_GPU))
    assert "failIfMajorPerformanceCaveat succeeds" in issue(r, "webgl_identity_reported")["message"]

    # an explicit "gpu" without a GPU: no WebGL headed; headless Chromium falls back to SwiftShader by itself
    assert "webgl_no_gpu" in codes(validate(Env(webgl="gpu"), ctx([], gpu_baseline=NO_GPU)), "warning")
    headless = ctx([], gpu_baseline=NO_GPU, display_available=False)  # no display and no Xvfb: the R2 fallback
    assert "webgl_no_gpu" in codes(validate(Env(webgl="gpu"), headless), "info")
    assert "webgl_no_gpu" not in codes(validate(Env(webgl="gpu"), headless), "warning")
    # no display but an Xvfb runs the profile headed on it, so its pages get no WebGL either
    on_xvfb = ctx([], gpu_baseline=NO_GPU, display_available=False, xvfb_available=True)
    assert "webgl_no_gpu" in codes(validate(Env(webgl="gpu"), on_xvfb), "warning")
    assert "webgl_no_gpu" in codes(validate(Env(webgl="gpu", headless=True), on_xvfb), "info")
    assert "webgl_no_gpu" not in codes(validate(Env(webgl="gpu"), ctx([], gpu_baseline=AMPERE)), "warning")

    r = validate(Env(**MASKED), ctx(ALL))  # not checked yet (it runs at registration and before the first start)
    assert "webgl_identity_no_bucket" in codes(r, "info")
    r = validate(Env(**MASKED), ctx(ALL, gpu_baseline=MAXWELL))
    assert "webgl_identity_no_bucket" in codes(r, "warning")
    assert "GPUAdapterInfo strings are empty" in issue(r, "webgl_identity_no_bucket")["message"]


WINDOWS = {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "platform": "Win32", **MASKED}
ANDROID = {"user_agent": "Mozilla/5.0 (Linux; Android 16; Pixel 9a)", **MASKED}
UHD770_D3D11 = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (Intel, Intel(R) UHD Graphics 770 (0x0000A780) "
                "Direct3D11 vs_5_0 ps_5_0, D3D11)"}  # fmt: skip
UHD770_MESA = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (Intel, Mesa Intel(R) UHD Graphics 770 (ADL-S "
               "GT1), OpenGL 4.6)"}  # fmt: skip


def test_the_os_buckets_are_captures_of_that_os(linux_gpu_host):
    """The Windows, Android and iOS buckets are captures of a device of that OS: Direct3D 11
    strings, HLSL and highp everywhere for Windows; Mali on ANGLE Vulkan for Android; WebKit's Apple GPU for iOS. Each
    is a valid identity and caps (the schema takes them), names only extensions Blink knows, and its sample counts
    never exceed its MAX_SAMPLES."""
    t = gpu.table()
    windows, android, ios = t["windows"][0], t["android"], t["ios"]
    assert windows["strings"][1].endswith("Direct3D11 vs_5_0 ps_5_0, D3D11)") and windows["webgpu"]["vendor"] == "intel"
    assert gpu.shader_output(windows["strings"][1]) == "hlsl:intel"
    assert android["strings"][1].startswith("ANGLE (ARM, Vulkan") and gpu.shader_language(android["strings"][1]) == "spirv"
    assert ios["strings"] == ["Apple Inc.", "Apple GPU"]
    blink = set(t["blink_extensions"])
    for b in (windows, android, ios):
        assert "capture" in b and b["id"]
        WebGLIdentity(mode="masked", unmasked_vendor=b["strings"][0], unmasked_renderer=b["strings"][1], webgpu=b["webgpu"])
        c = gpu.bucket_caps(b)
        assert set(c.ext1) <= blink and set(c.ext2) <= blink and "WEBGL_debug_renderer_info" in c.ext1
        assert all(max(n) <= c.limits["MAX_SAMPLES"] for n in c.samples.values())
    assert {p for p, v in gpu.bucket_caps(windows).precision.items() if v[2] != 23 and "FLOAT" in p} == set()
    assert "WEBGL_shader_pixel_local_storage" in t["extensions"]["ext2"]  # Chrome 158's desktop set


def test_the_buckets_keep_what_the_device_reports_and_say_what_swiftshader_cannot(linux_gpu_host):
    """The Windows bucket's sample counts are the capture's [16, 8, 4, 2, 1] (Direct3D 11 lists 1;
    patch 0020 with webgl_caps_samples_one lists it on Vulkan too); on SwiftShader the reported-only limits stay the
    bucket's (Pixel 9a's 2147483647, not SwiftShader's 278528), its point size and LOD bias are patch 0023's with
    swiftshader_point_lod, and what it cannot show (viewport, subpixel bits, pixel local storage planes) is named."""
    t = gpu.table()
    assert set(map(tuple, t["windows"][0]["samples"].values())) == {(16, 8, 4, 2, 1)}
    doc = emulation.webgl_caps_doc(gpu.bucket_caps(t["windows"][0]), frozenset({"webgl_caps_angle"}))
    assert doc["samples"][str(SAMPLE_FORMATS["RGBA8"])] == [16, 8, 4, 2, 1]
    raised = ["swiftshader_limits", "swiftshader_msaa"]
    android = gpu.resolve(Env(**ANDROID), NO_GPU, [*ALL, *raised]).webgl_caps.limits
    assert android["MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS"] == 2147483647  # REPORTED_LIMITS: patch 0020 reports it
    assert (android["SUBPIXEL_BITS"], android["MAX_VIEWPORT_DIMS"], android["ALIASED_POINT_SIZE_RANGE"]) == (4, 16384,
                                                                                                          1023)  # fmt: skip
    point_lod = gpu.resolve(Env(**ANDROID), NO_GPU, [*ALL, *raised, "swiftshader_point_lod"]).webgl_caps.limits
    assert (point_lod["ALIASED_POINT_SIZE_RANGE"], point_lod["MAX_TEXTURE_LOD_BIAS"]) == (1024, 126)
    assert gpu.raises_limits(gpu.bucket_caps(t["windows"][0]))  # its 1024 points need the raised mode
    win = gpu.above_swiftshader(t["windows"][0], [*raised, "swiftshader_point_lod"])
    assert win == ["MAX_VIEWPORT_DIMS 16384 (32767)",
                   "MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL 8 (16)"]  # fmt: skip
    assert "SUBPIXEL_BITS 4 (8)" in gpu.above_swiftshader(t["android"], [*raised, "swiftshader_point_lod"])
    row = issue(validate(Env(**WINDOWS), ctx([*ALL, *raised], gpu_baseline=NO_GPU)), "webgl_identity_bucket")
    assert "below the bucket's: ALIASED_POINT_SIZE_RANGE 1023 (1024), MAX_VIEWPORT_DIMS 16384" in row["message"]
    assert gpu.above_swiftshader(t["apple"], raised) == []  # the M4's 8 planes, as SwiftShader's
    # a WebGL hash of windows-chrome on SwiftShader: patch 0023 reports viewports to 65536 and
    # patch 0020 the device's combined planes, so the Direct3D 11 bucket's 32767 and 16 reach the page
    new = [*raised, "swiftshader_point_lod", "swiftshader_viewport", "webgl_caps_pls_reported"]
    assert gpu.above_swiftshader(t["windows"][0], new) == []
    caps = gpu.resolve(Env(**WINDOWS), NO_GPU, [*ALL, *new]).webgl_caps
    assert (caps.limits["MAX_VIEWPORT_DIMS"], caps.limits[PLS_REPORTED]) == (32767, 16)
    android = gpu.resolve(Env(**ANDROID), NO_GPU, [*ALL, *new]).webgl_caps.limits
    assert android["MAX_VIEWPORT_DIMS"] == 65536  # the Pixel 9a's, reported; drawn at most 16384 wide
    angle = frozenset({"webgl_caps_angle", "webgl_caps_ext_params"})
    assert PLS_REPORTED in emulation.webgl_caps_doc(caps, angle | {"webgl_caps_pls_reported"})["limits"]
    assert PLS_REPORTED not in emulation.webgl_caps_doc(caps, angle)["limits"]  # an older 0020 does not report it


def test_masked_follows_the_profiles_os_never_a_linux_string(linux_gpu_host, monkeypatch):
    """a Windows profile reads Direct3D 11 strings on SwiftShader and on a host GPU of the bucket's class,
    with patch 0026's HLSL and highp mediump; an Android one its phone GPU on any backend; on a GPU no Windows bucket
    covers (an NVIDIA here, none captured) masked is refused, at validation and again at launch, never Mesa's string
    and never WEBGL_debug_renderer_info removed. A Linux profile keeps this host's class."""
    feats = [*ALL, "webgl_identity_debug_shaders", "angle_shader_output", "angle_precision_highp"]
    win = gpu.table()["windows"][0]
    for baseline in (NO_GPU, UHD770_D3D11, UHD770_MESA):
        env = gpu.resolve(Env(**WINDOWS), baseline, feats)
        assert env.webgl_identity.unmasked_renderer == win["strings"][1] and not gpu.foreign_without_bucket(env)
    env = gpu.resolve(Env(**WINDOWS), NO_GPU, feats)
    flags = emulation.native_flags(env, frozenset(feats)) + emulation.swiftshader_flags(env, frozenset(feats))
    assert "--lds-angle-shader-output=hlsl:intel" in flags and identity(flags)["debug_shaders"] is True
    assert "--disable-angle-features=enablePrecisionQualifiers" in flags  # D3D11 reports mediump as highp
    assert "WEBGL_debug_shaders" in env.webgl_caps.ext1 and env.webgl_caps.limits["MAX_SAMPLES"] <= 16
    # on raised SwiftShader the bucket's limits as far as SwiftShader goes: D3D11's 32767 viewport is its 16384; the
    # Windows 11 PC's 16 samples SwiftShader rasterizes with patch 0025's swiftshader_msaa
    raised = gpu.resolve(Env(**WINDOWS), NO_GPU, [*feats, "swiftshader_limits", "swiftshader_msaa"]).webgl_caps.limits
    assert (raised["MAX_VIEWPORT_DIMS"], raised["MAX_TEXTURE_SIZE"], raised["MAX_SAMPLES"]) == (16384, 16384, 16)
    assert "webgl_identity_bucket" in codes(validate(Env(**WINDOWS), ctx(feats, gpu_baseline=NO_GPU)), "info")

    # WebGL auto on this Linux host's GPU: SwiftShader, Windows' bucket (two modes: another OS draws as its class)
    env = gpu.resolve(Env(**WINDOWS), AMPERE, feats)
    assert env.webgl == "swiftshader" and env.webgl_identity.unmasked_renderer == win["strings"][1]
    chosen = Env(**WINDOWS, webgl="gpu")  # this host's NVIDIA GPU chosen: no Windows bucket for it
    env = gpu.resolve(chosen, AMPERE, feats)
    assert env.webgl_identity.unmasked_renderer is None and gpu.foreign_without_bucket(env)
    bad = issue(validate(chosen, ctx(feats, gpu_baseline=AMPERE)), "webgl_identity_no_bucket")
    assert bad["level"] == "error" and "windows profile" in bad["message"] and "swiftshader" in bad["message"]
    assert issue(validate(chosen, ctx(feats)), "webgl_identity_no_bucket")["level"] == "info"  # unchecked

    android = gpu.table()["android"]
    for baseline in (NO_GPU, AMPERE):
        env = gpu.resolve(Env(**ANDROID), baseline, feats)
        assert env.webgl_identity.unmasked_renderer == android["strings"][1]
    assert "WEBGL_debug_shaders" in gpu.resolve(Env(**ANDROID), NO_GPU, feats).webgl_caps.ext1  # SPIR-V is its own
    assert "WEBGL_debug_shaders" in gpu.resolve(Env(**ANDROID), AMPERE, feats).webgl_caps.ext1  # auto: SwiftShader
    on_gpu = Env(**ANDROID, webgl="gpu")  # this host's GPU chosen: its GLSL is not a phone's
    assert "WEBGL_debug_shaders" not in gpu.resolve(on_gpu, AMPERE, feats).webgl_caps.ext1

    chromeos = Env(user_agent="Mozilla/5.0 (X11; CrOS x86_64 14541.0.0)", **MASKED)
    assert issue(validate(chromeos, ctx(feats, gpu_baseline=NO_GPU)), "webgl_identity_no_bucket")["level"] == "error"
    intel_mac = Env(**{**MAC_MASKED, "raster_arch": "x64-ml3"})  # no Apple GPU under an x86 Mac
    assert gpu.bucket_os(intel_mac) == "macos-x86" and gpu.resolve(intel_mac, NO_GPU).webgl_identity.unmasked_renderer is None
    # a profile that declares no OS is this host's own: on an Apple-silicon Mac its classes are arm64's, never x86's
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="darwin"))
    assert (emulation.raster_arch(Env()), emulation.audio_arch(Env()), gpu.bucket_os(Env())) == (
        "arm64", "arm64-apple", "macos")  # fmt: skip
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="linux"))
    linux = gpu.resolve(Env(**MASKED), AMPERE, feats)  # this host's own OS: its class, as before
    assert "NVIDIA" in linux.webgl_identity.unmasked_renderer and not gpu.foreign_without_bucket(linux)
    assert "Mesa" in gpu.resolve(Env(**MASKED), NO_GPU).webgl_identity.unmasked_renderer


def test_the_values_extensions_add_go_only_to_a_build_that_lowers_them(linux_gpu_host):
    """Section 7 (extension_parameters): a capture's point size, line width, anisotropy, LOD bias, subpixel bits,
    views and clip/cull distances are caps limits; patch 0020 with webgl_caps_ext_params lowers them, an older build
    and WebKit never get the names; a fractional value or one below the spec's minimum is none (a combined clip and
    cull count may be 0 only with no cull distances, as ANGLE on Metal reports them)."""
    from lds.runtime.webkit import caps_env
    from lds.schemas.environment import ext_param_limits

    params = {"webgl.core.ALIASED_POINT_SIZE_RANGE": [1, 511], "webgl2.core.ALIASED_POINT_SIZE_RANGE": [1, 1024],
              "webgl.core.ALIASED_LINE_WIDTH_RANGE": [1, 4095.9375],
              "webgl2.WEBGL_clip_cull_distance.MAX_CULL_DISTANCES_WEBGL": 0,
              "webgl2.WEBGL_clip_cull_distance.MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL": 0,
              "webgl2.core.MAX_SERVER_WAIT_TIMEOUT": 0}  # fmt: skip
    assert ext_param_limits(params) == {"ALIASED_POINT_SIZE_RANGE": 511, "MAX_CULL_DISTANCES_WEBGL": 0,
                                        "MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL": 0}  # fmt: skip
    culls = {**params, "webgl2.WEBGL_clip_cull_distance.MAX_CULL_DISTANCES_WEBGL": 8}
    assert "MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL" not in ext_param_limits(culls)
    with pytest.raises(ValueError, match="needs MAX_CULL_DISTANCES_WEBGL 0"):
        WebGLCaps(limits={"MAX_CULL_DISTANCES_WEBGL": 8, "MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL": 4})
    c = WebGLCaps(limits={"MAX_TEXTURE_SIZE": 4096, **ext_param_limits(params)})
    assert emulation.webgl_caps_doc(c, frozenset({"webgl_caps_angle", "webgl_caps_ext_params"}))["limits"] == c.limits
    assert emulation.webgl_caps_doc(c, frozenset({"webgl_caps_angle"}))["limits"] == {"MAX_TEXTURE_SIZE": 4096}
    assert caps_env(c.model_dump())["LDS_WEBGL_LIMITS"] == "MAX_TEXTURE_SIZE=4096"
    win = gpu.bucket_caps(gpu.table()["windows"][0]).limits  # Chrome on Direct3D 11's own
    assert (win["ALIASED_POINT_SIZE_RANGE"], win["MAX_CULL_DISTANCES_WEBGL"], win["MAX_VIEWS_OVR"]) == (1024, 8, 4)


def test_the_doctor_row(linux_gpu_host):
    assert gpu.doctor_check(None)[0] == "warning"
    status, message, hint = gpu.doctor_check(None, probe_enabled=False)  # the hint says why refreshing won't help
    assert status == "warning" and "LDS_GPU_PROBE=false" in message and "refresh" not in hint
    status, message, _ = gpu.doctor_check(AMPERE)
    assert status == "ok" and "NVIDIA Ampere" in message
    status, message, hint = gpu.doctor_check(NO_GPU)
    assert status == "warning" and "software, on SwiftShader" in message and "lowers security" in message and hint


def test_the_profile_diagnostics_compare_the_bucket_strings_a_page_reads(linux_gpu_host):  # AMPERE: a Linux GPU
    from lds.diagnostics.service import analyze, realism

    env = gpu.resolve(Env(**MASKED), AMPERE)  # as browser_report resolves it, like the launch
    ident = env.webgl_identity
    seen = {"available": True, "debugRendererInfo": True}
    seen |= {"unmaskedVendor": ident.unmasked_vendor, "unmaskedRenderer": ident.unmasked_renderer}
    params = {"webgl_identity": "EMULATED (LDS patch)"}
    assert analyze(env, params, {"webgl": seen})["checks"]["webgl_identity"]["result"] == "match"
    host = {**seen, "unmaskedRenderer": NVIDIA_GL}  # the bucket was not applied
    assert analyze(env, params, {"webgl": host})["checks"]["webgl_identity"]["result"] == "mismatch"
    note = next(n for n in realism(env, {"webgl": seen})["notes"] if n["code"] == "webgl_identity_reported")
    assert "the bucket's" in note["message"] and "this machine's GPU" in note["message"]
    soft = gpu.resolve(Env(**MASKED), NO_GPU)
    seen |= {"unmaskedRenderer": soft.webgl_identity.unmasked_renderer}
    note = next(n for n in realism(soft, {"webgl": seen})["notes"] if n["code"] == "webgl_identity_reported")
    assert "renders in software (SwiftShader)" in note["message"] and "failIfMajorPerformanceCaveat" in note["message"]


FAKE_CHROME = """import sys, time
open({args!r}, "w").write(" ".join(sys.argv[1:]) + "\\n")
sys.stderr.write("noise before\\n")
sys.stderr.write('[1:1:1119/000000.000000:INFO:CONSOLE:1] "' + {line!r} + '", source: data:text/html,x (1)\\n')
sys.stderr.flush()
time.sleep(60)
"""


async def test_the_probe_reads_the_page_and_stops_chromium(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, "CAPS_PAGE", tmp_path / "unbuilt.html")  # the stand-in logs no caps page's line
    args = tmp_path / "args"
    nvidia = 'LDS-GPU-PROBE{"vendor":"Google Inc. (NVIDIA Corporation)","renderer":"' + NVIDIA_GL + '","sampled":'
    for line, want in (
        (nvidia + "[255,0,0,255]}", AMPERE),
        # a GPU whose shaders sample no texture (build 26 on a Mac: 0,0,0,0) is no GPU for WebGL auto
        (nvidia + "[0,0,0,0]}", {"gpu.hardware": False, "gpu.unmasked_renderer": NVIDIA_GL,
                                 "gpu.unusable": gpu.NO_SAMPLING.format(renderer=NVIDIA_GL, sampled=[0, 0, 0, 0])}),
        ("LDS-GPU-PROBE{}", NO_GPU),
        (
            'LDS-GPU-PROBE{"vendor":"Google Inc. (Google)","renderer":"ANGLE (Google, Vulkan 1.3.0 (SwiftShader '
            'Device (Subzero) (0x0000C0DE)), SwiftShader driver)"}',
            {"gpu.hardware": False},
        ),
    ):
        chrome = stand_in(tmp_path / "chrome", FAKE_CHROME.format(args=str(args), line=line))
        t = time.monotonic()
        seen = await gpu.probe(chrome, display=True, timeout=20)
        assert time.monotonic() - t < 10  # read as soon as it is logged, then the group is stopped
        assert {k: seen[k] for k in want} == want and seen["gpu.probe"] == "display"
        recorded = args.read_text()
        assert "--enable-logging=stderr" in recorded and "--headless" not in recorded
        assert "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" in recorded
    monkeypatch.setattr(gpu.shutil, "which", lambda _name: None)  # no display, no xvfb-run: headless
    assert (await gpu.probe(chrome, display=False, timeout=20))["gpu.probe"] == "headless"
    assert args.read_text().startswith("--headless=new ")
    chrome = stand_in(tmp_path / "chrome", "raise SystemExit(1)")  # Chromium did not start: nothing is recorded
    assert await gpu.probe(chrome, display=True, timeout=20) is None


@pytest.mark.skipif(not gpu.shutil.which("Xvfb"), reason="Xvfb not installed")
async def test_concurrent_xvfb_probes_do_not_collide(tmp_path, monkeypatch):
    """Multiple builds probing simultaneously on Xvfb (as at startup) each get an atomic -displayfd display and
    cannot race on :99 as `xvfb-run -a` does."""
    monkeypatch.setattr(gpu, "CAPS_PAGE", tmp_path / "missing.html")
    body = """import json, os, sys, time
disp = os.environ.get("DISPLAY", "")
auth = os.environ.get("XAUTHORITY", "")
assert disp.startswith(":") and auth and os.path.isfile(auth), (disp, auth)
time.sleep(0.2)
sys.stderr.write('LDS-GPU-PROBE' + json.dumps({"vendor": "V", "renderer": disp, "sampled": [255, 0, 0, 255]}) + '", source: x\\n')
sys.stderr.flush()
"""
    chrome = stand_in(tmp_path / "chrome", body)
    results = await asyncio.gather(*(gpu.probe(chrome, display=False, timeout=20) for _ in range(4)))
    assert all(r is not None and r["gpu.probe"] == "xvfb" for r in results), results
    displays = [r["gpu.unmasked_renderer"] for r in results if r is not None]
    assert len(set(displays)) == 4, displays


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX's (Windows: the tree, killed at once)")
async def test_the_probe_stops_a_group_member_that_outlives_chromium(tmp_path):
    """A group member that ignores SIGTERM and outlives the leader is killed too."""
    chrome, pid = tmp_path / "chrome", tmp_path / "pid"
    chrome.write_text(f"#!/bin/sh\n(trap '' TERM; sleep 60) 2>/dev/null &\necho $! > {pid}\nexit 0\n")
    chrome.chmod(0o755)
    assert await gpu.probe(chrome, display=True, timeout=20) is None
    child = int(pid.read_text())
    for _ in range(50):
        try:
            if "Z" in Path(f"/proc/{child}/stat").read_text().split()[2]:
                break
        except OSError:  # gone (also between a look and the read: ENOENT or ESRCH)
            break
        await asyncio.sleep(0.1)
    else:
        raise AssertionError("the probe left a process of its group running")


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX's (Windows: the tree, killed at once)")
async def test_the_probe_stops_chromium_before_its_group(tmp_path):
    """Chromium gets SIGTERM alone and ends its zygote itself; one SIGTERM to the group also ended the zygote
    while Chromium launched a child, which it takes as fatal (SIGABRT, "Did not receive ping from zygote child")."""
    got, ready = tmp_path / "got", tmp_path / "ready"
    # the first signal the zygote gets: TERM from a group signal, else WINCH, the browser's own shutdown of it (sigwait
    # takes the lower number first when both are pending; a handler, as macOS drops a blocked signal it would ignore)
    zygote = f"""import signal
signal.signal(signal.SIGWINCH, lambda *_: None)
signal.pthread_sigmask(signal.SIG_BLOCK, {{signal.SIGTERM, signal.SIGWINCH}})
open({str(ready)!r}, "w").write("1")
open({str(got)!r}, "w").write(signal.Signals(signal.sigwait({{signal.SIGTERM, signal.SIGWINCH}})).name)
"""
    chrome = stand_in(tmp_path / "chrome", f"""import signal, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", {zygote!r}, "--type=zygote"])
def shutdown(*_):
    child.send_signal(signal.SIGWINCH)
    child.wait()
    sys.exit(0)
signal.signal(signal.SIGTERM, shutdown)
time.sleep(60)
""")
    proc = await asyncio.create_subprocess_exec(str(chrome), "--user-data-dir=x", start_new_session=True)
    for _ in range(100):
        if ready.exists():
            break
        await asyncio.sleep(0.05)
    await gpu._stop(proc, str(chrome))
    assert got.read_text() == "SIGWINCH" and proc.returncode == 0


async def test_the_probe_stops_what_left_its_group_and_removes_its_directory(tmp_path):
    """A process with the probe's directory on its command line (xvfb-run's Xvfb: its auth file) that left the
    group is stopped too, and the directory goes."""
    pid = tmp_path / "pid"
    detach = "import time; time.sleep(60)"
    chrome = stand_in(tmp_path / "chrome", f"""import subprocess, sys
p = subprocess.Popen([sys.executable, "-c", {detach!r}, sys.argv[1]], start_new_session=True)
open({str(pid)!r}, "w").write(str(p.pid) + " " + sys.argv[1].split("=", 1)[1])
""")
    assert await gpu.probe(chrome, display=True, timeout=20) is None
    child, profile = pid.read_text().split()
    for _ in range(50):
        try:
            if gpu.psutil.Process(int(child)).status() == gpu.psutil.STATUS_ZOMBIE:
                break
        except gpu.psutil.NoSuchProcess:
            break
        await asyncio.sleep(0.1)
    else:
        raise AssertionError("the probe left a process with its directory running")
    assert not Path(profile).parent.exists()


async def test_registration_probes_each_build_once_and_a_launch_waits_for_it(
    api, container, tmp_path, monkeypatch, linux_gpu_host
):
    calls = []

    async def fake(path, display, timeout=45, **_where):
        calls.append(path)
        await asyncio.sleep(0.05)
        return {**NO_GPU, "gpu.probe": "display"}

    monkeypatch.setattr(gpu, "probe", fake)
    container.settings.gpu_probe = True
    build_id = await _fake_build(container, tmp_path, ["webgl_identity", "webgl_caps"])
    builds = {b.id: b for b in await container.browsers.refresh_builds()}
    await asyncio.gather(*container.browsers._probes.values())
    verified = {b for b in builds.values() if b.available and not (b.lds_patch or {}).get("unverified")}
    assert len(calls) == len(verified) and build_id in {b.id for b in verified}
    here = container.browsers.launch_context()[0]  # kept for the context it ran in (headless here)
    seen = container.browsers.gpu.get(build_id, here)
    assert seen["gpu.hardware"] is False and seen["gpu.sha256"] == builds[build_id].lds_patch["chrome_sha256"]
    assert "gpu.hardware" not in container.browsers.gpu.get(build_id)  # not the build's: another context's
    await container.browsers.refresh_builds()
    assert len(calls) == len(verified)  # nothing new: no probe

    body = {"name": "auto", "browser_build_id": build_id, "environment": schema_env(**MASKED)}
    p = (await api.post("/profiles", json=body)).json()
    assert p["environment"]["webgl"] == "auto" and p["environment"]["webgl_identity"] == {"mode": "masked"}
    assert p["compatibility"]["params"]["webgl_identity"] == "EMULATED (LDS patch)", p["compatibility"]
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert {"--use-angle=swiftshader", "--enable-unsafe-swiftshader"} <= set(spec.args)
    assert identity(spec.args)["unmasked_renderer"] == gpu.table()["software"]["strings"][1]  # not SwiftShader's
    # The software bucket stays within the build's SwiftShader capabilities.
    assert spec.environment["webgl"] == "swiftshader" and caps(spec.args)["limits"]["MAX_TEXTURE_SIZE"] == 8192
    raised = gpu.resolve(Env(**MASKED), NO_GPU, ["swiftshader_limits"])
    assert caps(emulation.native_flags(raised, frozenset(ALL)))["limits"]["MAX_TEXTURE_SIZE"] == 16384
    assert not any(a.startswith("--lds-swiftshader") for a in spec.args)  # this fake build lacks the feature

    # a rebuilt binary is probed again before its first launch; the launch waits for that result
    container.browsers.gpu.update(build_id, {"gpu.sha256": "old"}, here)
    monkeypatch.setattr(gpu, "probe", lambda path, display, timeout=45, **_where: _ampere(calls, path))
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert not any(a.startswith("--use-angle") for a in spec.args)  # the GPU; SwiftShader only as Chromium's fallback
    assert identity(spec.args)["unmasked_renderer"].startswith("ANGLE (NVIDIA Corporation, NVIDIA GeForce RTX 3060")


async def test_a_failed_probe_neither_fails_a_launch_nor_reruns_at_every_launch(
    api, container, tmp_path, monkeypatch, linux_gpu_host
):
    calls = []

    async def broken(path, display, timeout=45, **_where):
        calls.append(path)
        raise OSError("disk full")

    monkeypatch.setattr(gpu, "probe", broken)
    container.settings.gpu_probe = True
    build_id = await _fake_build(container, tmp_path, ["webgl_identity", "webgl_caps"])
    body = {"name": "p", "browser_build_id": build_id, "environment": schema_env(**MASKED)}
    p = await container.profiles.get((await api.post("/profiles", json=body)).json()["id"])
    for _ in range(2):  # starts without a baseline: masked removes WEBGL_debug_renderer_info, auto keeps the GPU
        spec, _ = await container.browsers._build_spec(p)
        assert identity(spec.args) == {"masked": True} and not any(a.startswith("--use-angle") for a in spec.args)
    assert len(calls) == 1
    await container.browsers.refresh_builds()  # a refresh tries again
    await asyncio.gather(*container.browsers._probes.values())
    assert calls.count(calls[0]) == 2


async def test_a_probe_from_before_the_pages_were_built_runs_again_once_they_are(
    container, tmp_path, monkeypatch, linux_gpu_host
):
    """A server started before its web UI was built (copied in later on Windows) recorded its probe without the
    gpu-probe page's values and the CPU raster: once the pages are there, the next refresh probes again."""
    from lds.runtime.browser import manager

    calls, rasters = [], []

    async def fake(path, display, timeout=45, **_where):
        calls.append(path)
        caps = {"webgl2.samples": {"RGBA8": [4]}} if gpu.CAPS_PAGE.is_file() else {}
        return {**NO_GPU, "gpu.probe": "display", **caps}

    async def raster(path, arches):
        rasters.append(path)
        return {a: dict.fromkeys(gpu.RASTER_KEYS, "x") for a in arches}

    monkeypatch.setattr(gpu, "probe", fake)
    monkeypatch.setattr(gpu, "raster_probe", raster)
    monkeypatch.setattr(gpu, "RASTER_PAGE", tmp_path / "dist" / "raster.html")
    monkeypatch.setattr(gpu, "CAPS_PAGE", tmp_path / "dist" / "gpu-probe.html")
    monkeypatch.setattr(manager, "_raster_arches", lambda b: ["arm64"])
    container.settings.gpu_probe = True
    build_id = await _fake_build(container, tmp_path, ["webgl_identity", "webgl_caps"])
    here = container.browsers.launch_context()[0]

    async def refresh():
        path = next(b.path for b in await container.browsers.refresh_builds() if b.id == build_id)
        await asyncio.gather(*container.browsers._probes.values())
        return calls.count(Path(path)), rasters.count(Path(path))

    assert await refresh() == (1, 0)  # no pages yet: no raster recorded, nothing to measure caps with
    assert "gpu.raster" not in container.browsers.gpu.get(build_id)
    assert await refresh() == (1, 0)  # current while the pages are missing
    (tmp_path / "dist").mkdir()
    gpu.RASTER_PAGE.write_text("")
    gpu.CAPS_PAGE.write_text("")
    assert await refresh() == (2, 1)
    seen = container.browsers.gpu.get(build_id, here)
    assert seen["webgl2.samples"] == {"RGBA8": [4]} and seen["gpu.raster"] == {"arm64": dict.fromkeys(gpu.RASTER_KEYS, "x")}
    assert await refresh() == (2, 1)  # current now
    # a record from before this fix: an empty raster and no caps_page mark heal on the next refresh
    container.browsers.gpu.update(build_id, {"gpu.raster": {}})
    container.browsers.gpu.update(build_id, {"gpu.caps_page": None}, here)
    assert await refresh() == (3, 2)
    assert container.browsers.gpu.get(build_id, here)["gpu.raster"]


async def _ampere(calls, path):
    calls.append(path)
    return {**AMPERE, "gpu.probe": "display"}


def _migration():
    path = Path(__file__).parents[2] / "backend" / "migrations" / "versions" / "0004_gpu.py"
    spec = importlib.util.spec_from_file_location("lds_migration_0004_gpu", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_migration_brings_stored_profiles_templates_and_lab_profiles_to_the_bucket_and_auto():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from lds.devicelab.schemas import WebGLSettings

    old = {
        "webgl": "gpu",
        "webgl_identity": {"mode": "masked", "masked_style": "removed"},
        "webgpu_adapter_masked": True,
        "noise": "profile",
    }
    rows = {
        "profiles": ("environment", [old, {"webgl": "disabled"}, {"noise": "device"}]),
        "device_templates": ("data", [{"name": "t", "environment": {"webgl": "gpu"}}, {"name": "u"}]),
        "lab_profiles": ("configuration_settings", [{"webgl": {"identity": "masked", "webgpu_adapter_masked": False}}]),
        "lab_sessions": ("profile_doc", [{"resolved": {"env": old}, "profile": {"configuration_settings": {}}}]),
    }
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        for table, (column, docs) in rows.items():
            conn.execute(sa.text(f"CREATE TABLE {table} (id TEXT, {column} JSON)"))
            for i, doc in enumerate(docs):
                conn.execute(sa.text(f"INSERT INTO {table} VALUES (:i, :d)"), {"i": str(i), "d": json.dumps(doc)})
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        got = {
            t: [json.loads(v) for (v,) in conn.execute(sa.text(f"SELECT {c} FROM {t} ORDER BY id"))]
            for t, (c, _) in rows.items()
        }
    new = {"webgl": "auto", "webgl_identity": {"mode": "masked"}, "noise": "profile"}
    assert got["profiles"] == [new, {"webgl": "disabled"}, {"noise": "device", "webgl": "auto"}]
    for env in got["profiles"]:
        Env.model_validate(env)  # the current schema takes every stored environment
    assert got["device_templates"] == [{"name": "t", "environment": {"webgl": "auto"}}, {"name": "u"}]
    assert got["lab_profiles"] == [{"webgl": {"identity": "masked"}}]
    WebGLSettings.model_validate(got["lab_profiles"][0]["webgl"])
    assert got["lab_sessions"] == [{"resolved": {"env": new}, "profile": {"configuration_settings": {}}}]
