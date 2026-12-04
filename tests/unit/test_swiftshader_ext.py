"""In the backend: the device's extensions SwiftShader lacks (patch 0025's ext mode: dual-source
blending, norm16, SNORM and RGB9E5 attachments, provoking vertex; the stock parallel-compile switch) and MSAA with 2,
8 and 16 samples (patch 0025 behind --lds-swiftshader=limits): the plan rows, the switches, the validator and the
report's check of a session's capture. The effect in the browser: tests/integration/test_native_swiftshader.py."""

from lds.devicelab.report import build_report
from lds.runtime.browser import gpu
from lds.schemas.environment import BrowserEnvironmentConfig, WebGLCaps, WebGLIdentity
from lds.services.consistency import Context, validate
from tests.unit.test_swiftshader_class import ALL as G2
from tests.unit.test_swiftshader_class import flags, with_obs
from tests.unit.test_webgl_device_caps import PIXEL_SAMPLES, host, no_gpu, pixel, plan

ALL = [*G2, "swiftshader_ext", "swiftshader_msaa"]
EXT2 = ["EXT_render_snorm", "EXT_texture_norm16", "WEBGL_blend_func_extended", "WEBGL_provoking_vertex",
        "WEBGL_render_shared_exponent"]  # fmt: skip
STANDARD = {"1": 2, "2": 3, "4": 5, "8": 9, "16": 17}  # count + 1 coverage levels at the standard sample locations


def phone(**values):
    """The Pixel 9a with the extensions its Vulkan capture lists beyond SwiftShader's, and its coverage levels."""
    base = pixel()
    ext1 = [*base.value("gpu", "webgl.extensions"), "WEBGL_blend_func_extended"]
    ext2 = [*base.value("gpu", "webgl2.extensions"), *EXT2]
    return with_obs(pixel(), **{"gpu:webgl.extensions": ext1, "gpu:webgl2.extensions": ext2,
                                "gpu:webgl2.msaa_levels": {"1": 2, "4": 5, "8": 9, "16": 17}, **values})  # fmt: skip


def test_sa4_the_device_extensions_swiftshader_lacks_are_allowed_and_turn_its_ext_mode_on():
    r, rows = plan(phone(), host(no_gpu(), ALL))
    caps = r.env.webgl_caps
    assert set(EXT2) <= set(caps.ext2) and "WEBGL_blend_func_extended" in caps.ext1
    for ctx in ("webgl", "webgl2"):
        assert f"gpu.{ctx}.extensions.missing_on_host" not in rows
        row = rows[f"gpu.{ctx}.extensions"]
        assert row.plan == "APPLY" and row.accuracy == "bit_exact" and "patch 0025" in row.reason, row
    assert "--lds-swiftshader=limits,fp16,ext" in flags(r.env, ALL)
    assert "--enable-angle-features=enableParallelCompileAndLink" not in flags(r.env, ALL)  # Android Chrome lacks it
    # the stock parallel compile for a device that has KHR_parallel_shader_compile (any build)
    win = WebGLCaps(ext1=["KHR_parallel_shader_compile"], ext2=["KHR_parallel_shader_compile"])
    env = BrowserEnvironmentConfig(webgl_caps=win)
    assert "--enable-angle-features=enableParallelCompileAndLink" in flags(env, G2)
    assert not any(f.startswith("--lds-swiftshader") for f in flags(env, ALL))  # no ext-mode extension named
    # a build without patch 0025: the plan says what it lacks, nothing is switched on
    r, rows = plan(phone(), host(no_gpu(), G2))
    row = rows["gpu.webgl2.extensions.missing_on_host"]
    assert set(row.source) == set(EXT2) and "patch 0025 (feature swiftshader_ext)" in row.reason, row
    assert not set(EXT2) & set(r.env.webgl_caps.ext2) and "--lds-swiftshader=limits,fp16" in flags(r.env, G2)


def test_sa4_what_swiftshader_cannot_show_says_why():
    apple = with_obs(pixel(), **{"gpu:webgl.extensions": ["WEBGL_compressed_texture_pvrtc", "EXT_blend_compressor",
                                                          "WEBKIT_WEBGL_compressed_texture_pvrtc"]})  # fmt: skip
    _, rows = plan(apple, host(no_gpu(), ALL))
    row = rows["gpu.webgl.extensions.missing_on_host"]
    assert row.plan == "UNSUPPORTED" and row.alternative and "decodes it" in row.reason, row
    assert "EXT_blend_compressor, WEBKIT_WEBGL_compressed_texture_pvrtc: not a WebGL extension" in row.reason
    # on a GPU host, the device's extensions SwiftShader has point to the backend choice
    gpu_host = {**gpu.swiftshader_caps(ALL), "gpu.hardware": True, "webgl.extensions": ["ANGLE_instanced_arrays"]}
    _, rows = plan(phone(), host(gpu_host, ALL), configuration_settings={"webgl": {"backend": "gpu"}})
    assert "SwiftShader shows them" in rows["gpu.webgl.extensions.missing_on_host"].reason


def test_sa4_validator_and_masked_bucket():
    no_gpu_host = {"gpu.hardware": False}
    caps = WebGLCaps(ext2=["WEBGL_blend_func_extended", "KHR_parallel_shader_compile", "WEBGL_compressed_texture_pvrtc"])
    env = BrowserEnvironmentConfig(webgl="auto", webgl_caps=caps)

    def issues(features):
        ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                      build_patch={"features": features}, gpu_baseline=no_gpu_host)  # fmt: skip
        return {i["code"]: i for i in validate(env, ctx).issues}

    with_ext = issues(ALL)
    assert "WEBGL_blend_func_extended" in with_ext["webgl_extensions_swiftshader"]["message"]
    assert "KHR_parallel_shader_compile" in with_ext["webgl_extensions_swiftshader"]["message"]
    assert with_ext["webgl_pvrtc_unsupported"]["level"] == "warning"
    assert issues(G2)["webgl_extensions_unsupported"]["level"] == "warning"
    # the masked software bucket (every GPU-less host): its whole list, with ext mode and parallel compile
    bucket = gpu.bucket_caps(gpu.table()["software"])
    shown = gpu.swiftshader_caps(ALL)
    assert set(bucket.ext1) <= set(shown["webgl.extensions"]) and set(bucket.ext2) <= set(shown["webgl2.extensions"])
    on = flags(BrowserEnvironmentConfig(webgl_caps=bucket), ALL)
    assert "--lds-swiftshader=limits,ext" in on and "--enable-angle-features=enableParallelCompileAndLink" in on


def test_sa5_sample_counts_above_four_and_the_coverage_levels():
    r, rows = plan(phone(), host(no_gpu(), ALL))
    caps = r.env.webgl_caps
    assert caps.limits["MAX_SAMPLES"] == 16 and caps.samples == PIXEL_SAMPLES
    assert rows["gpu.webgl.limits.MAX_SAMPLES"].plan == "APPLY" and "gpu.webgl2.samples.above_host" not in rows
    assert gpu.raises_limits(caps) and gpu.raises_limits(WebGLCaps(samples={"RGBA8": [8, 4]}))
    assert not gpu.raises_limits(WebGLCaps(samples={"RGBA8": [4]}))
    row = rows["gpu.webgl2.msaa_levels"]
    assert row.plan == "APPLY" and row.accuracy == "class" and row.mechanism == "NATIVE (LDS patch)", row
    assert row.requested == {"1": 2, "4": 5, "8": 9, "16": 17} and "standard sample locations" in row.reason
    # the session's capture page measures the levels again: applied when equal for the counts applied
    seen = with_obs(phone(), **{"gpu:webgl2.msaa_levels": STANDARD})
    out = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl2.msaa_levels"]["result"] == "APPLIED"
    fewer = with_obs(phone(), **{"gpu:webgl2.msaa_levels": {**STANDARD, "16": 9}})  # 16 listed, 8 rasterized
    out = {x["parameter"]: x for x in build_report(r.rows, fewer, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl2.msaa_levels"]["result"] == "MISMATCH"
    # a device whose 16 samples share heights: not the standard locations SwiftShader has
    r, rows = plan(phone(**{"gpu:webgl2.msaa_levels": {"1": 2, "16": 9}}), host(no_gpu(), ALL))
    assert rows["gpu.webgl2.msaa_levels"].requested == {"1": 2}
    differs = rows["gpu.webgl2.msaa_levels.differs"]
    assert differs.plan == "UNSUPPORTED" and "not the standard ones" in differs.reason, differs
    # a build without patch 0025: 4 samples at most, and what would have more
    r, rows = plan(phone(), host(no_gpu(), G2))
    assert "patches 0023 and 0025" in rows["gpu.webgl.limits.MAX_SAMPLES"].reason
    assert rows["gpu.webgl2.msaa_levels"].requested == {"1": 2, "4": 5}
    assert set(rows["gpu.webgl2.msaa_levels.differs"].source) == {"8", "16"}


def test_sb13_pvrtc_is_decoded_on_swiftshader_for_an_apple_identity_only():
    """Patch 0081 (angle_pvrtc): with an Apple GPU's --lds-angle-shader-output ANGLE's Vulkan backend decodes PVRTC,
    so the Apple bucket's list on SwiftShader keeps it; a build without the feature or another GPU: as before."""
    apple = gpu.table()["apple"]["strings"][1]
    on = [*ALL, "angle_shader_output", "angle_pvrtc"]
    assert gpu.pvrtc_decoded(apple, on) and not gpu.pvrtc_decoded(apple, [*ALL, "angle_shader_output"])
    assert not gpu.pvrtc_decoded("ANGLE (Qualcomm, Adreno (TM) 740, OpenGL ES 3.2)", on)
    ident = WebGLIdentity(mode="device", unmasked_vendor="Google Inc. (Apple)", unmasked_renderer=apple)
    env = BrowserEnvironmentConfig(webgl="auto", webgl_caps=WebGLCaps(ext2=[gpu.PVRTC]), webgl_identity=ident)

    def codes(features):
        ctx = Context(runtime="chromium", isolation="process", build_version="158.0.8127.88",
                      build_patch={"features": features}, gpu_baseline={"gpu.hardware": False})  # fmt: skip
        return {i["code"] for i in validate(env, ctx).issues}

    assert "webgl_pvrtc_unsupported" not in codes(on)
    assert "webgl_pvrtc_unsupported" in codes([*ALL, "angle_shader_output"])
    # Device Lab: the caps are made before the identity is set; the macOS Chrome session lost PVRTC so
    base = pixel()
    mac = with_obs(base, **{"gpu:webgl.unmasked_renderer": apple, "gpu:webgl.unmasked_vendor": "Google Inc. (Apple)",
                            "gpu:webgl.extensions": [*base.value("gpu", "webgl.extensions"), gpu.PVRTC],
                            "gpu:webgl2.extensions": [*base.value("gpu", "webgl2.extensions"), gpu.PVRTC]})  # fmt: skip
    for features, kept in ((on, True), ([*ALL, "angle_shader_output"], False)):
        caps = plan(mac, host(no_gpu(), features))[0].env.webgl_caps
        assert (gpu.PVRTC in caps.ext1 and gpu.PVRTC in caps.ext2) is kept, caps
