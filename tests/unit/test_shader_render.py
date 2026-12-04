"""In the backend: getTranslatedShaderSource in the device's backend language (patch 0026,
--lds-angle-shader-output) and SwiftShader drawing as a GPU (patch 0027, --lds-swiftshader-render; the stock
emulateDithering): the launch's switches, the validator, the Device Lab plan from the capture's probes and the report's
check of a session's capture. The effect in the browser: tests/integration/test_native_shader_render.py."""

import base64
import json

from lds.devicelab.report import build_report
from lds.devicelab.resolve import NOT_CAPTURED
from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import BrowserEnvironmentConfig, WebGLCaps, WebGLIdentity, WebGLRender
from lds.services.consistency import Context, validate
from tests.unit.test_swiftshader_class import flags, with_obs
from tests.unit.test_swiftshader_ext import ALL as G3
from tests.unit.test_webgl_device_caps import host, no_gpu, pixel, plan

G3 = [*G3, "webgl_identity", "webgl_identity_debug_shaders"]  # step g3's build, with patch 0006
ALL = [*G3, "angle_shader_output", "swiftshader_render"]
MAC = "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)"
WIN = "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)"
VANADIUM = "ANGLE (ARM, Mali-G715, OpenGL ES 3.2)"
PIXEL_VK = "ANGLE (ARM, Vulkan 1.4.343 (Mali-G715 (0xB8A20000)), Mali-G715)"
GPU_MATH = {"sin": -21.6, "cos": -21.5, "tan": -17.2, "acos": -22.0, "exp2": -22.6, "sin_large": -12.4}


def ident(found: list[str]) -> dict:
    sw = next(f for f in found if f.startswith("--lds-webgl-identity="))
    return json.loads(base64.b64decode(sw.partition("=")[2]))


def device(renderer: str, **env) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig(webgl_identity=WebGLIdentity(mode="device", unmasked_renderer=renderer), **env)


def test_sa6_the_renderer_names_the_language_and_the_vendor():
    assert [gpu.shader_output(r) for r in (MAC, WIN, VANADIUM, PIXEL_VK)] == ["msl:apple", "hlsl:nvidia", "essl:arm",
                                                                              None]  # fmt: skip
    assert gpu.shader_language(PIXEL_VK) == "spirv" and gpu.shader_language("Apple GPU") is None
    assert gpu.shader_output("ANGLE (Intel Inc., Intel(R) Iris(TM) Plus Graphics OpenGL Engine, OpenGL 4.1)") is None
    assert gpu.shader_output("ANGLE (ATI Technologies Inc., AMD Radeon Pro 5500M OpenGL Engine, D3D11)") == "hlsl:amd"
    assert gpu.shader_output("ANGLE (Qualcomm, Adreno (TM) 740, OpenGL ES 3.2)") == "essl:qualcomm"
    assert gpu.shader_output("ANGLE (Imagination Technologies, PowerVR B-Series BXM-8-256, OpenGL ES 3.2)") == (
        "essl:powervr"
    )
    assert gpu.shader_output("ANGLE (Samsung, Xclipse 940, OpenGL ES 3.2)") == "essl:other"


def test_sa6_the_launch_translates_for_the_device_backend_or_keeps_its_own():
    for renderer, output in ((MAC, "msl:apple"), (WIN, "hlsl:nvidia"), (VANADIUM, "essl:arm")):
        for webgl in ("swiftshader", "gpu"):  # rendering stays on either; the translation is the device's
            found = emulation.native_flags(device(renderer, webgl=webgl), frozenset(ALL))
            assert f"--lds-angle-shader-output={output}" in found and ident(found)["debug_shaders"] is True
    # a Vulkan device: SwiftShader is ANGLE Vulkan, its own SPIR-V dump; a GPU host's GL backend is not
    found = emulation.native_flags(device(PIXEL_VK, webgl="swiftshader"), frozenset(ALL))
    assert ident(found)["debug_shaders"] is True and not any("shader-output" in f for f in found)
    found = emulation.native_flags(device(PIXEL_VK, webgl="gpu"), frozenset(ALL))
    assert "debug_shaders" not in ident(found)
    # a build without patch 0026: Blink hides WEBGL_debug_shaders (patch 0006), nothing else
    found = emulation.native_flags(device(MAC, webgl="gpu"), frozenset(G3))
    assert "debug_shaders" not in ident(found) and not any("shader-output" in f for f in found)


def validated(env: BrowserEnvironmentConfig, features, baseline=None) -> dict:
    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                  build_patch={"features": list(features)}, gpu_baseline=baseline or {"gpu.hardware": False})  # fmt: skip
    r = validate(env, ctx)
    return {"issues": {i["code"]: i for i in r.issues}, "params": r.params, "accuracy": r.accuracy}


def test_sa6_validator_names_the_language_or_why_it_is_hidden():
    got = validated(device(MAC), ALL)["issues"]
    assert "MSL (Metal)" in got["webgl_translated_shader"]["message"] and "webgl_debug_shaders_hidden" not in got
    got = validated(device(MAC), G3)["issues"]
    assert "patch 0026" in got["webgl_debug_shaders_hidden"]["message"]
    got = validated(device(PIXEL_VK), ALL)["issues"]
    assert "SPIR-V" in got["webgl_translated_shader"]["message"]
    gpu_host = {"gpu.hardware": True}
    got = validated(device(PIXEL_VK, webgl="gpu"), ALL, gpu_host)["issues"]
    assert "HLSL, MSL and ESSL only" in got["webgl_debug_shaders_hidden"]["message"]


def test_sa6_plan_and_report():
    doc = with_obs(pixel(), **{"gpu:webgl.unmasked_renderer": MAC,
                                "gpu:webgl.translated_shader": {"language": "msl", "vertex": "a", "fragment": "b"}})
    r, rows = plan(doc, host(no_gpu(), ALL), configuration_settings={"webgl": {"identity": "device"}})
    row = rows["gpu.webgl.translated_shader"]
    assert row.plan == "APPLY" and row.requested == {"language": "msl"} and row.accuracy == "class", row
    assert row.mechanism == "EMULATED (LDS patch)" and "patch 0026" in row.reason, row
    assert "WEBGL_debug_shaders" in r.env.webgl_caps.ext1 and "gpu.webgl.extensions.hidden_by_identity" not in rows
    seen = with_obs(doc, **{"gpu:webgl.translated_shader": {"language": "msl", "vertex": "c", "fragment": "d"},
                            "gpu:backend": "ANGLE Metal"})  # the page derives it from the reported renderer
    out = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl.translated_shader"]["result"] == "APPLIED"
    assert out["gpu.backend"]["result"] == "APPLIED", out["gpu.backend"]
    spirv = with_obs(doc, **{"gpu:webgl.translated_shader": {"language": "spirv", "vertex": "c", "fragment": "d"}})
    out = {x["parameter"]: x for x in build_report(r.rows, spirv, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl.translated_shader"]["result"] == "MISMATCH"
    # without patch 0026 the extension is hidden and says what would translate
    r, rows = plan(doc, host(no_gpu(), G3), configuration_settings={"webgl": {"identity": "device"}})
    hidden = rows["gpu.webgl.extensions.hidden_by_identity"]
    assert hidden.plan == "UNSUPPORTED" and "patch 0026" in hidden.reason and "gpu.webgl.translated_shader" not in rows


def test_sa8_launch_defaults_and_the_one_angle_feature_list():
    env = BrowserEnvironmentConfig()
    assert "--lds-swiftshader-render=math,filter8" in flags(env, ALL)
    assert not any("emulateDithering" in f for f in flags(env, ALL))  # a desktop profile: no dither
    android = BrowserEnvironmentConfig(platform="Linux armv81", mobile=True,
                                       user_agent="Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36",
                                       webgl_caps=WebGLCaps(ext1=["KHR_parallel_shader_compile"]))  # fmt: skip
    on = [f for f in flags(android, ALL) if f.startswith("--enable-angle-features=")]
    assert on == ["--enable-angle-features=enableParallelCompileAndLink,emulateDithering"], on
    own = BrowserEnvironmentConfig(webgl_render=WebGLRender(filter_bits=0, math=False, dither=False))
    assert not any(f.startswith(("--lds-swiftshader-render", "--enable-angle-features")) for f in flags(own, ALL))
    floor = BrowserEnvironmentConfig(webgl_render=WebGLRender(filter_bits=6, filter_floor=True))
    assert "--lds-swiftshader-render=math,filter6floor" in flags(floor, ALL)
    assert not any("swiftshader-render" in f for f in flags(env, G3))  # a build without patch 0027
    gpu_host = emulation.native_flags(env.model_copy(update={"webgl": "gpu"}), frozenset(ALL))
    assert not any("swiftshader-render" in f for f in gpu_host)


def test_sa8_validator():
    got = validated(BrowserEnvironmentConfig(), ALL)
    assert got["params"]["webgl_render"] == "NATIVE (LDS patch)" and got["accuracy"]["webgl_render"] == "plausible"
    assert "8-bit weights" in got["issues"]["webgl_render"]["message"]
    assert validated(BrowserEnvironmentConfig(), G3)["issues"]["webgl_render_unsupported"]["level"] == "warning"
    on_gpu = validated(BrowserEnvironmentConfig(webgl="gpu", webgl_render=WebGLRender(math=True)), ALL)
    assert on_gpu["params"]["webgl_render"] == "UNSUPPORTED" and "webgl_render_host_gpu" in on_gpu["issues"]


def drawing(**values):
    return with_obs(pixel(), **{"gpu:webgl.dither": {"RGB565": True, "RGBA4": True, "RGB5_A1": False, "pattern": "p"},
                                "gpu:webgl.filtering": {"bits": 8, "rounding": "floor"},
                                "gpu:webgl.math": GPU_MATH, **values})  # fmt: skip


def test_sa8_plan_from_the_capture_and_the_report():
    r, rows = plan(drawing(), host(no_gpu(), ALL))
    assert r.env.webgl_render == WebGLRender(dither=True, filter_bits=8, filter_floor=True, math=True)
    dither, filt, math = rows["gpu.webgl.dither"], rows["gpu.webgl.filtering"], rows["gpu.webgl.math"]
    assert dither.plan == "APPLY" and dither.mechanism == "NATIVE" and dither.accuracy == "plausible", dither
    assert dither.requested == dict.fromkeys(("RGB565", "RGBA4", "RGB5_A1"), True)
    assert filt.requested == {"bits": 8, "rounding": "floor"} and filt.mechanism == "NATIVE (LDS patch)", filt
    assert math.requested == GPU_MATH and math.accuracy == "plausible", math
    assert "--lds-swiftshader-render=math,filter8floor" in flags(r.env, ALL)
    # the session's capture: math within a factor 8 of the device's errors, filtering and dither equal
    session = {**GPU_MATH, "sin": -20.5, "acos": -22.7, "tan": -19.0}
    seen = drawing(**{"gpu:webgl.math": session, "gpu:webgl.dither": dict.fromkeys(("RGB565", "RGBA4", "RGB5_A1"),
                                                                                    True)})  # fmt: skip
    out = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    assert [out[p]["result"] for p in ("gpu.webgl.dither", "gpu.webgl.filtering", "gpu.webgl.math")] == ["APPLIED"] * 3
    coarse = drawing(**{"gpu:webgl.math": {**session, "sin": -12.6}, "gpu:webgl.filtering": {"bits": 11,
                                                                                           "rounding": "nearest"}})
    out = {x["parameter"]: x for x in build_report(r.rows, coarse, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl.math"]["result"] == out["gpu.webgl.filtering"]["result"] == "MISMATCH"


def test_sa8_math_modes_follow_the_devices_gpu():
    """Patch 0027's math modes (swiftshader_math_modes): an Apple GPU's accurate reduction (sin of large inputs), a
    Mali's coarse tan; a build without the feature keeps the one GPU class."""
    modes = [*ALL, "swiftshader_math_modes"]
    apple = {**GPU_MATH, "sin": -23.7, "tan": -22.9, "sin_large": -23.2}  # a MacBook Air M4
    r, rows = plan(drawing(**{"gpu:webgl.math": apple}), host(no_gpu(), modes))
    assert (r.env.webgl_render.math_precise, r.env.webgl_render.tan_rcp) == (True, False)
    assert "--lds-swiftshader-render=math_precise,filter8floor" in flags(r.env, modes)
    assert "(math_precise)" in rows["gpu.webgl.math"].reason
    mali = {**GPU_MATH, "sin": -22.5, "tan": -11.9, "sin_large": -14.2}  # a Pixel 9a
    r, _rows = plan(drawing(**{"gpu:webgl.math": mali}), host(no_gpu(), modes))
    assert (r.env.webgl_render.math_precise, r.env.webgl_render.tan_rcp) == (False, True)
    assert "--lds-swiftshader-render=math,tan_rcp12,filter8floor" in flags(r.env, modes)
    r, _rows = plan(drawing(**{"gpu:webgl.math": apple}), host(no_gpu(), ALL))  # an older build: one class
    assert not r.env.webgl_render.math_precise and "--lds-swiftshader-render=math,filter8floor" in flags(r.env, ALL)


def test_sa8_math_asks_only_what_swiftshader_shows_within_a_factor_8():
    """Direct3D 11 on a UHD 770 computes asin, acos and atan to 2^-14..2^-16.5, SwiftShader
    to 2^-22..2^-24 in either mode: the row asks for the rest and an UNSUPPORTED row names these, so the session's
    report is APPLIED instead of a MISMATCH the plan had promised away. Math on matches more functions (sin, cos)."""
    d3d11 = {"sin": -22.8, "cos": -22.8, "tan": -16.2, "asin": -14, "acos": -14.4, "atan": -16.5, "exp": -21.3,
             "exp2": -24, "log": -23.6, "log2": -24.2, "pow": -20.9, "sqrt": -24, "inversesqrt": -25, "sin_large": -23.1}
    r, rows = plan(drawing(**{"gpu:webgl.math": d3d11}), host(no_gpu(), ALL))
    assert r.env.webgl_render.math is True  # the old rule (acos coarser than 2^-16) turned it off: sin and cos lost
    other = rows["gpu.webgl.math.other"]
    assert other.plan == "UNSUPPORTED" and set(other.source) == {"asin", "acos", "atan", "sin_large"}, other
    assert "asin 2^-24.3 (the device's 2^-14)" in other.reason
    asked = rows["gpu.webgl.math"].requested
    assert set(asked) == set(d3d11) - set(other.source) and asked["sin"] == -22.8
    # the session on Linux (after2): what it asked for is within a factor 8
    seen = drawing(**{"gpu:webgl.math": {"sin": -20.5, "cos": -21.7, "tan": -19, "asin": -24.3, "acos": -22.7,
                                         "atan": -23.4, "exp": -21.5, "exp2": -22.5, "log": -23.6, "log2": -23.8,
                                         "pow": -20.7, "sqrt": -24.1, "inversesqrt": -25, "sin_large": -13}})  # fmt: skip
    out = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl.math"]["result"] == "APPLIED", out["gpu.webgl.math"]


def test_sa8_what_is_not_captured_or_not_drawn_by_swiftshader():
    old = with_obs(pixel(), **{"gpu:webgl.dither": None, "gpu:webgl.filtering": None, "gpu:webgl.math": None})
    r, rows = plan(old, host(no_gpu(), ALL))
    assert r.env.webgl_render is None  # LDS's defaults at launch
    for p in ("gpu.webgl.dither", "gpu.webgl.filtering", "gpu.webgl.math"):
        assert rows[p].plan == "INFO" and NOT_CAPTURED in rows[p].reason, rows[p]
    fine = drawing(**{"gpu:webgl.filtering": {"bits": 11, "rounding": "nearest"}, "gpu:webgl.math": {"sin": -12.6}})
    r, rows = plan(fine, host(no_gpu(), ALL))
    assert r.env.webgl_render.filter_bits == 0 and r.env.webgl_render.math is False
    # WebGL2 off: the math probe (floatBitsToUint) cannot run in the session; applied, not compared
    r, rows = plan(drawing(**{"gpu:webgl2.available": False}), host(no_gpu(), ALL))
    assert rows["gpu.webgl.math"].plan == "INFO" and "needs WebGL2" in rows["gpu.webgl.math"].reason
    assert r.env.webgl_render.math is True and rows["gpu.webgl.filtering"].plan == "APPLY"
    _, rows = plan(drawing(), host(no_gpu(), G3))
    assert rows["gpu.webgl.math"].plan == "UNSUPPORTED" and "patch 0027" in rows["gpu.webgl.math"].reason
    gpu_host = {**gpu.swiftshader_caps(ALL), "gpu.hardware": True}
    _, rows = plan(drawing(), host(gpu_host, ALL), configuration_settings={"webgl": {"backend": "gpu"}})
    assert rows["gpu.webgl.filtering"].plan == "INFO" and "its own way" in rows["gpu.webgl.filtering"].reason


def test_swiftshader_works_on_the_devices_count_of_threads():
    """Patch 0072: SwiftShader's worker threads are the profile's hardwareConcurrency (at most 16, SwiftShader's own
    cap), so a WebGPU workload's spread across workgroups does not count this host's cores; none without a count or
    the patch."""
    phone = BrowserEnvironmentConfig(hardware_concurrency=8)
    assert "--lds-swiftshader-threads=8" in flags(phone, [*ALL, "swiftshader_threads"])
    assert "--lds-swiftshader-threads=16" in flags(phone.model_copy(update={"hardware_concurrency": 24}),
                                                   [*ALL, "swiftshader_threads"])  # fmt: skip
    assert not any("swiftshader-threads" in f for f in flags(phone, ALL))
    assert not any("swiftshader-threads" in f for f in flags(BrowserEnvironmentConfig(), [*ALL, "swiftshader_threads"]))
