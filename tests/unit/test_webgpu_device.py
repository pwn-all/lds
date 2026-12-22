"""In the backend: WebGPU without a GPU (patch 0028, --lds-webgpu-software on SwiftShader) and shaped to the
device (--lds-webgpu-caps: features, limits, canvas format, no fallback adapter; patch 0029 raises SwiftShader's
limits): the schema, the launch's switches, the validator, the Device Lab plan and the report's check of a session's
capture. The effect in the browser: tests/integration/test_native_webgpu.py."""

import base64
import json

import pytest
from pydantic import ValidationError

from lds.devicelab.report import build_report
from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import WEBGPU_LIMITS, BrowserEnvironmentConfig, WebGPUCaps
from tests.unit.test_shader_render import ALL as G4
from tests.unit.test_shader_render import validated
from tests.unit.test_swiftshader_class import flags, with_obs
from tests.unit.test_webgl_device_caps import host, no_gpu, pixel, plan

G5 = [*G4, "webgpu_software", "webgpu_caps", "swiftshader_webgpu_limits"]
G6 = [*G5, "swiftshader_shader_f16", "swiftshader_primitive_index"]  # patches 0054, 0055
# A Pixel 9a (Chrome 147 on GrapheneOS)
PIXEL_FEATURES = ["atomic-vec2u-min-max", "bgra8unorm-storage", "core-features-and-limits", "depth-clip-control",
                  "depth32float-stencil8", "dual-source-blending", "float32-blendable", "float32-filterable",
                  "indirect-first-instance", "primitive-index", "rg11b10ufloat-renderable", "shader-f16",
                  "subgroup-size-control", "subgroups", "texture-component-swizzle", "texture-compression-astc",
                  "texture-compression-astc-sliced-3d", "texture-compression-etc2", "texture-compression-unaligned",
                  "texture-formats-tier1", "texture-formats-tier2", "timestamp-query"]  # fmt: skip
PIXEL_LIMITS = {
    "maxBindGroups": 4, "maxBindGroupsPlusVertexBuffers": 24, "maxBindingsPerBindGroup": 1000,
    "maxBufferSize": 4294967292, "maxColorAttachmentBytesPerSample": 128, "maxColorAttachments": 8,
    "maxComputeInvocationsPerWorkgroup": 1024, "maxComputeWorkgroupSizeX": 1024, "maxComputeWorkgroupSizeY": 1024,
    "maxComputeWorkgroupSizeZ": 64, "maxComputeWorkgroupStorageSize": 32768, "maxComputeWorkgroupsPerDimension": 65535,
    "maxDynamicStorageBuffersPerPipelineLayout": 8, "maxDynamicUniformBuffersPerPipelineLayout": 10,
    "maxImmediateSize": 64, "maxInterStageShaderVariables": 28, "maxSampledTexturesPerShaderStage": 48,
    "maxSamplersPerShaderStage": 16, "maxStorageBufferBindingSize": 2147483644, "maxStorageBuffersInFragmentStage": 16,
    "maxStorageBuffersInVertexStage": 16, "maxStorageBuffersPerShaderStage": 16,
    "maxStorageTexturesInFragmentStage": 8, "maxStorageTexturesInVertexStage": 8, "maxStorageTexturesPerShaderStage": 8,
    "maxTextureArrayLayers": 2048, "maxTextureDimension1D": 16384, "maxTextureDimension2D": 16384,
    "maxTextureDimension3D": 2048, "maxUniformBufferBindingSize": 65536, "maxUniformBuffersPerShaderStage": 12,
    "maxVertexAttributes": 30, "maxVertexBufferArrayStride": 2048, "maxVertexBuffers": 8,
    "minStorageBufferOffsetAlignment": 256, "minUniformBufferOffsetAlignment": 256,
}  # fmt: skip
PIXEL_ADAPTER = {"vendor": "arm", "architecture": "valhall", "device": "", "description": "", "is_fallback": False,
                 "subgroup_min_size": 16, "subgroup_max_size": 16}  # fmt: skip
UNAVAILABLE_ON_SWIFTSHADER = ["atomic-vec2u-min-max", "primitive-index", "shader-f16"]


def pixel9a(**values):
    return with_obs(pixel(), **{"gpu:webgpu.features": PIXEL_FEATURES, "gpu:webgpu.limits": PIXEL_LIMITS,
                                "gpu:webgpu.adapter": PIXEL_ADAPTER, "gpu:webgpu.available": True,
                                "gpu:webgpu.canvas_format": "rgba8unorm", **values})  # fmt: skip


def caps_doc(found: list[str]) -> dict:
    sw = next(f for f in found if f.startswith("--lds-webgpu-caps="))
    return json.loads(base64.b64decode(sw.partition("=")[2]))


def test_the_schema_takes_the_devices_values_and_refuses_what_no_adapter_reports():
    caps = WebGPUCaps(features=PIXEL_FEATURES, limits=PIXEL_LIMITS, canvas_format="rgba8unorm")
    assert caps.limits == PIXEL_LIMITS and set(PIXEL_LIMITS) <= set(WEBGPU_LIMITS)
    WebGPUCaps(limits={"minUniformBufferOffsetAlignment": 32})  # Apple's: better than the default
    for bad in (
        {"limits": {"maxTextureDimension2D": 4096}},  # below WebGPU's default 8192
        {"limits": {"minUniformBufferOffsetAlignment": 512}},  # worse than the default alignment
        {"limits": {"minStorageBufferOffsetAlignment": 48}},  # no power of two
        {"limits": {"maxTexelBufferElements": 65536}},  # no WebGPU limit
        {"features": ["Shader-F16"]},
        {"canvas_format": "rgba16float"},
    ):
        with pytest.raises(ValidationError):
            WebGPUCaps.model_validate(bad)


def test_the_launch_runs_webgpu_on_swiftshader_without_a_gpu_and_shapes_it():
    masked = {"mode": "masked", "unmasked_vendor": "Google Inc. (Intel)", "unmasked_renderer": "ANGLE (Intel)"}
    env = BrowserEnvironmentConfig(webgl_identity=masked, webgpu_caps=WebGPUCaps(features=PIXEL_FEATURES,
                                   limits=PIXEL_LIMITS, canvas_format="rgba8unorm"))  # fmt: skip
    software = env.model_copy(update={"webgl": "swiftshader", "global_privacy_control": True})
    launch = emulation.chromium_flags(software, G5)
    assert "--use-vulkan=swiftshader" in launch and "--enable-features=GlobalPrivacyControlForce,Vulkan" in launch
    assert "--use-vulkan=swiftshader" not in emulation.chromium_flags(software, G4)
    # patch 0028's GL texture for the canvas: no Vulkan, so Skia rasters every 2D canvas on GL, as on Windows
    gl = emulation.chromium_flags(software, [*G5, "webgpu_canvas_gl"])
    assert "--use-vulkan=swiftshader" not in gl and "--enable-features=GlobalPrivacyControlForce" in gl
    found = flags(env, G5)
    assert "--lds-webgpu-software" in found and "--use-webgpu-adapter=swiftshader" in found
    doc = caps_doc(found)
    assert doc == {"features": PIXEL_FEATURES, "limits": PIXEL_LIMITS, "canvas_format": "rgba8unorm", "fallback": False}
    # the Pixel's limits are above stock SwiftShader's (compute 1024, 48 textures): its raised ones; dual-source
    # blending and the texture-format tiers come from its ext mode (patch 0025)
    assert {"limits", "ext"} <= set(next(f for f in found if f.startswith("--lds-swiftshader=")).split("=")[1].split(","))
    assert "lds-webgpu-caps" in emulation.FILE_SWITCHES  # the device's values stay off /proc/<pid>/cmdline
    # the host identity keeps SwiftShader's own adapter: no fallback key, isFallbackAdapter stays true
    assert "fallback" not in caps_doc(flags(env.model_copy(update={"webgl_identity": None}), G5))
    # a profile without the device's caps reads its platform's format (Chromium's choice when built), not the build's
    for ua, fmt in (("Windows NT 10.0; Win64; x64", "bgra8unorm"), ("X11; Linux x86_64", "rgba8unorm")):
        plain = BrowserEnvironmentConfig(user_agent=f"Mozilla/5.0 ({ua}) Chrome/158.0.0.0 Safari/537.36")
        assert emulation.webgpu_caps_doc(plain, frozenset(G5)) == {"canvas_format": fmt}
    off = flags(env.model_copy(update={"webgpu": "disabled"}), G5)
    assert not [f for f in off if "webgpu" in f and f != "--disable-features=WebGPUService"
                and not f.startswith("--lds-webgpu-caps=")]  # fmt: skip
    assert caps_doc(off) == {"canvas_format": "rgba8unorm"}  # navigator.gpu stays: only its canvas format
    windows = BrowserEnvironmentConfig(webgpu="disabled", user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
    assert emulation.webgpu_caps_doc(windows, frozenset(G5)) == {"canvas_format": "bgra8unorm"}
    gpu_host = emulation.native_flags(env.model_copy(update={"webgl": "gpu"}), frozenset(G5))  # its own adapter
    assert "--lds-webgpu-software" not in gpu_host and "fallback" not in caps_doc(gpu_host)
    assert not [f for f in flags(env, G4) if "webgpu" in f]  # a build without patch 0028: nothing


def test_swiftshaders_webgpu_reference_follows_the_builds_features():
    stock, raised = gpu.swiftshader_webgpu(G4), gpu.swiftshader_webgpu(G5)
    assert stock["webgpu.limits"]["maxComputeInvocationsPerWorkgroup"] == 256 and "shader-f16" not in stock
    assert raised["webgpu.limits"]["maxComputeInvocationsPerWorkgroup"] == 1024
    assert {"dual-source-blending", "texture-formats-tier1"} <= set(raised["webgpu.features"])
    # every Pixel limit but the two buffer sizes fits SwiftShader with patches 0023 and 0029
    above = sorted(k for k, v in PIXEL_LIMITS.items() if WEBGPU_LIMITS[k][0] == "max" and v > raised["webgpu.limits"][k])
    assert above == ["maxBufferSize", "maxStorageBufferBindingSize"]
    assert gpu.raises_webgpu_limits(WebGPUCaps(limits=PIXEL_LIMITS))
    assert not gpu.raises_webgpu_limits(WebGPUCaps(limits={"maxTextureDimension2D": 8192}))
    assert gpu.gained_webgpu_features(WebGPUCaps(features=PIXEL_FEATURES)) == [
        "dual-source-blending", "texture-formats-tier1", "texture-formats-tier2"]  # fmt: skip


def test_the_plan_for_the_pixel_9a_on_a_host_without_a_gpu():
    r, rows = plan(pixel9a(), host(no_gpu(), G5))
    assert rows["gpu.webgpu"].plan == "APPLY" and rows["gpu.webgpu"].mechanism == "NATIVE (LDS patch)"
    caps = r.env.webgpu_caps
    assert caps.features == sorted(set(PIXEL_FEATURES) - set(UNAVAILABLE_ON_SWIFTSHADER))
    assert rows["gpu.webgpu.features"].accuracy == "bit_exact"
    missing = rows["gpu.webgpu.features.missing_on_host"]
    assert missing.plan == "UNSUPPORTED" and missing.requested is None and missing.source == UNAVAILABLE_ON_SWIFTSHADER
    assert "shaderFloat16" in missing.reason and "geometry shaders" in missing.reason and "64-bit" in missing.reason
    assert caps.limits == {k: v for k, v in PIXEL_LIMITS.items() if k not in ("maxBufferSize",
                                                                                "maxStorageBufferBindingSize")}
    for name in ("maxBufferSize", "maxStorageBufferBindingSize"):
        row = rows[f"gpu.webgpu.limits.{name}"]
        assert row.plan == "UNSUPPORTED" and "1 GiB" in row.reason and row.alternative, row
    assert "raised limits" in rows["gpu.webgpu.limits.maxComputeInvocationsPerWorkgroup"].reason
    assert caps.canvas_format == "rgba8unorm" and rows["gpu.webgpu.canvas_format"].plan == "APPLY"
    sub = rows["gpu.webgpu.subgroup_sizes"]
    assert sub.plan == "UNSUPPORTED" and sub.source == [16, 16] and "4-lane" in sub.reason
    want = {"vendor": "arm", "architecture": "valhall", "is_fallback": False}
    assert rows["gpu.webgpu.adapter"].requested == want  # auto: the device's identity on SwiftShader too
    _, rows = plan(pixel9a(), host(no_gpu(), G5), configuration_settings={"webgl": {"identity": "host"}})
    assert "gpu.webgpu.adapter" not in rows  # GPU identity host: SwiftShader's own strings, nothing to plan
    # device identity: the snapshot's strings, reported as a GPU's
    r, rows = plan(pixel9a(), host(no_gpu(), G5), configuration_settings={"webgl": {"identity": "device"}})
    assert rows["gpu.webgpu.adapter"].requested == want and r.env.webgl_identity.webgpu.vendor == "arm"
    assert "fallback" in caps_doc(flags(r.env, G5)) and caps_doc(flags(r.env, G5))["fallback"] is False


def test_a_build_with_patches_0054_and_0055_shows_shader_f16_and_primitive_index_on_swiftshader():
    """SwiftShader's ext mode adds shader-f16 (patch 0054: 16-bit arithmetic and buffer access) and primitive-index
    (patch 0055: PrimitiveId without geometry shaders) in a build with them; the plan applies the Pixel 9a's, the launch
    passes the ext mode for them alone, and a build without them says which patch adds them."""
    assert {"shader-f16", "primitive-index"} <= set(gpu.swiftshader_webgpu(G6)["webgpu.features"])
    assert not {"shader-f16", "primitive-index"} & set(gpu.swiftshader_webgpu(G5)["webgpu.features"])
    assert gpu.gained_webgpu_features(WebGPUCaps(features=PIXEL_FEATURES), G6) == [
        "dual-source-blending", "primitive-index", "shader-f16", "texture-formats-tier1", "texture-formats-tier2"]  # fmt: skip
    r, rows = plan(pixel9a(), host(no_gpu(), G6))
    assert r.env.webgpu_caps.features == sorted(set(PIXEL_FEATURES) - {"atomic-vec2u-min-max"})
    row = rows["gpu.webgpu.features"]
    assert row.plan == "APPLY" and row.accuracy == "bit_exact", row
    assert "patches 0025, 0054, 0055" in row.reason and "rounds it to the nearest binary16" in row.reason
    missing = rows["gpu.webgpu.features.missing_on_host"]
    assert missing.source == ["atomic-vec2u-min-max"] and "64-bit" in missing.reason
    for only in ("shader-f16", "primitive-index"):  # the device's only feature SwiftShader lacks stock
        env = BrowserEnvironmentConfig(webgpu_caps=WebGPUCaps(features=[only]))
        assert "--lds-swiftshader=ext" in flags(env, G6), only
        assert not [f for f in flags(env, G5) if f.startswith("--lds-swiftshader=")], only
    _, rows = plan(pixel9a(), host(no_gpu(), G5))
    why = rows["gpu.webgpu.features.missing_on_host"].reason
    assert "patch 0054, feature swiftshader_shader_f16, adds it" in why
    assert "patch 0055, feature swiftshader_primitive_index, adds it" in why


def test_the_plan_says_what_a_build_or_a_device_lacks():
    _, rows = plan(pixel9a(), host(no_gpu(), G4))  # no patch 0028: Chromium offers no adapter without a GPU
    assert rows["gpu.webgpu"].plan == "UNSUPPORTED" and "patch 0028" in rows["gpu.webgpu"].reason
    assert "gpu.webgpu.features" not in rows
    _, rows = plan(pixel9a(), host(no_gpu(), G5), configuration_settings={"webgl": {"backend": "disabled"}})
    assert rows["gpu.webgpu"].plan == "UNSUPPORTED" and "WebGL is off" in rows["gpu.webgpu"].reason
    r, rows = plan(pixel9a(**{"gpu:webgpu.available": False}), host(no_gpu(), G5))
    assert r.env.webgpu == "disabled" and rows["gpu.webgpu"].requested is False and r.env.webgpu_caps is None
    # an older capture: no canvas format, no subgroup sizes; Chromium's choice for Android still applies
    old = pixel9a(**{"gpu:webgpu.canvas_format": None, "gpu:webgpu.adapter": {"vendor": "arm"}})
    r, rows = plan(old, host(no_gpu(), G5))
    assert r.env.webgpu_caps.canvas_format == "rgba8unorm" and "collector 1.6.0" in rows["gpu.webgpu.canvas_format"].reason
    assert rows["gpu.webgpu.subgroup_sizes"].plan == "NOT_REQUESTED"
    # Safari's values are another engine's: its renderable float features and its untiered Metal limits
    safari = pixel9a(**{"gpu:webgpu.features": ["float32-renderable", "shader-f16", "timestamp-query"],
                        "gpu:webgpu.limits": {"maxBindGroups": 11, "minUniformBufferOffsetAlignment": 32}})
    r, rows = plan(safari, host(no_gpu(), G5))
    assert rows["gpu.webgpu.features.not_chromium"].source == ["float32-renderable"]
    assert "top tier" in rows["gpu.webgpu.limits.maxBindGroups"].reason
    assert rows["gpu.webgpu.limits.minUniformBufferOffsetAlignment"].plan == "UNSUPPORTED"
    assert r.env.webgpu_caps.features == ["timestamp-query"] and r.env.webgpu_caps.limits == {}


def test_the_report_checks_the_sessions_adapter():
    r, _ = plan(pixel9a(), host(no_gpu(), G5), configuration_settings={"webgl": {"identity": "device"}})
    caps = r.env.webgpu_caps
    session = pixel9a(**{
        "gpu:webgpu.features": caps.features,
        "gpu:webgpu.limits": {**PIXEL_LIMITS, "maxBufferSize": 1073741824, "maxStorageBufferBindingSize": 1073741824},
        "gpu:webgpu.adapter": {**PIXEL_ADAPTER, "subgroup_min_size": 4, "subgroup_max_size": 4},
    })  # fmt: skip
    out = {x["parameter"]: x for x in build_report(r.rows, session, r.env, "157.0.8103.78", None, None)["rows"]}
    for p in ("gpu.webgpu", "gpu.webgpu.features", "gpu.webgpu.canvas_format", "gpu.webgpu.adapter",
              "gpu.webgpu.limits.maxComputeInvocationsPerWorkgroup", "gpu.webgpu.limits.maxTextureDimension2D"):
        assert out[p]["result"] == "APPLIED", out[p]
    assert out["gpu.webgpu.limits.maxBufferSize"]["result"] == "UNSUPPORTED"
    assert out["gpu.webgpu.limits.maxBufferSize"]["observed"] == 1073741824  # what the session has instead
    assert out["gpu.webgpu.subgroup_sizes"]["observed"] == [4, 4]
    fallback = pixel9a(**{"gpu:webgpu.features": caps.features, "gpu:webgpu.adapter": {**PIXEL_ADAPTER,
                                                                                       "is_fallback": True}})
    out = {x["parameter"]: x for x in build_report(r.rows, fallback, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgpu.adapter"]["result"] == "MISMATCH"  # SwiftShader still said it is a fallback adapter


def test_the_validator_says_where_webgpu_runs_and_what_it_lacks():
    caps = WebGPUCaps(features=PIXEL_FEATURES, limits=PIXEL_LIMITS)
    masked = {"mode": "masked"}
    got = validated(BrowserEnvironmentConfig(webgpu_caps=caps, webgl_identity=masked), G5)
    assert "SwiftShader's Vulkan adapter" in got["issues"]["webgpu_software"]["message"]
    assert "isFallbackAdapter false" in got["issues"]["webgpu_software"]["message"]
    assert got["params"]["webgpu"] == got["params"]["webgpu_caps"] == "NATIVE (LDS patch)"
    assert "shader-f16" in got["issues"]["webgpu_features_unavailable"]["message"]
    assert "maxBufferSize" in got["issues"]["webgpu_limits_unavailable"]["message"]
    old = validated(BrowserEnvironmentConfig(webgpu_caps=caps), G4)
    assert old["issues"]["webgpu_no_adapter"]["level"] == "warning" and "webgpu_caps_unsupported" in old["issues"]
    assert old["params"]["webgpu"] == "NATIVE" and old["params"]["webgpu_caps"] == "UNSUPPORTED"
    off = validated(BrowserEnvironmentConfig(webgpu="disabled"), G5)["issues"]
    assert "webgpu_software" not in off and "webgpu_no_adapter" not in off
    gpu_host = validated(BrowserEnvironmentConfig(webgl="gpu"), G5, {"gpu.hardware": True})["issues"]
    assert "webgpu_software" not in gpu_host and "webgpu_no_adapter" not in gpu_host


def test_the_validator_says_when_webgpu_caps_change_webgl_on_swiftshader():
    """WebGPU caps alone turn on SwiftShader's limits and ext modes, which WebGL shows too: unless the WebGL caps
    name what changes, the validator says so (a Device Lab profile always has the snapshot's WebGL caps)."""
    caps = WebGPUCaps(features=["dual-source-blending"], limits={"maxComputeInvocationsPerWorkgroup": 1024})
    got = validated(BrowserEnvironmentConfig(webgpu_caps=caps), G5)["issues"]["webgpu_changes_webgl"]
    for name in ("MAX_TEXTURE_SIZE", "MAX_ARRAY_TEXTURE_LAYERS", "sample counts", "WEBGL_blend_func_extended",
                 "EXT_texture_norm16"):  # fmt: skip
        assert name in got["message"], got
    assert got["level"] == "warning" and got["field"] == "environment.webgpu_caps"
    # WebGL caps that name the raised limits, samples and allow-lists: WebGL stays as they say
    t = gpu.table()
    raised = {k: t["swiftshader"][c][k] for c in ("webgl.limits", "webgl2.limits")
              for k, v in t["swiftshader_limits"][c].items() if v != t["swiftshader"][c].get(k)}  # fmt: skip
    webgl = {"limits": {k: min(v) if isinstance(v, list) else v for k, v in raised.items()},
             "samples": t["swiftshader"]["webgl2.samples"], "ext1": [], "ext2": []}  # fmt: skip
    env = BrowserEnvironmentConfig(webgpu_caps=caps, webgl_caps=webgl)
    assert "webgpu_changes_webgl" not in validated(env, G5)["issues"]
    stock = WebGPUCaps(limits={"maxComputeInvocationsPerWorkgroup": 256})  # nothing above stock SwiftShader
    assert "webgpu_changes_webgl" not in validated(BrowserEnvironmentConfig(webgpu_caps=stock), G5)["issues"]


def test_subgroup_sizes_on_a_gpu_host_are_the_devices_only_where_its_adapter_has_them():
    """A host GPU's own subgroup sizes are a host trait: INFO only when the registration probe saw the device's."""
    gpu_host = {**no_gpu(), "gpu.hardware": True, "webgpu.available": True}
    for probed, want in ((None, "UNSUPPORTED"), ([32, 32], "UNSUPPORTED"), ([16, 16], "INFO")):
        baseline = {**gpu_host, **({"webgpu.subgroup_sizes": probed} if probed else {})}
        _, rows = plan(pixel9a(), host(baseline, G5), configuration_settings={"webgl": {"backend": "gpu"}})
        assert rows["gpu.webgpu"].plan == "INFO" and "host's own" in rows["gpu.webgpu"].reason  # where: the host
        row = rows["gpu.webgpu.subgroup_sizes"]
        assert (row.plan, row.source) == (want, [16, 16]), row
        assert bool(row.alternative) == (want == "UNSUPPORTED") and ("not probed" in row.reason) == (probed is None)


def test_subgroup_widths_select_software_execution_and_keep_host_probes_measured():
    features = [*G6, "swiftshader_subgroups"]
    for vendor, arch, expected in (
        ("apple", "metal-3", [32, 32]),
        ("arm", "valhall", [16, 16]),
        ("arm", "gen-5", [16, 16]),
        ("qualcomm", "adreno-6xx", [32, 64]),
        ("qualcomm", "adreno-7xx", [64, 128]),
        ("qualcomm", "adreno-8xx", [64, 64]),
        ("intel", "gen-12lp", [8, 16]),
    ):
        adapter = {"vendor": vendor, "architecture": arch}
        assert gpu.subgroup_sizes(adapter) is None
        assert gpu.subgroup_sizes(adapter, defaults=True) == expected
    for adapter, expected in (
        ({"vendor": "apple"}, [32, 32]),
        ({**PIXEL_ADAPTER, "subgroup_min_size": 8}, [8, 16]),
    ):
        r, rows = plan(pixel9a(**{"gpu:webgpu.adapter": adapter}), host(no_gpu(), features))
        row = rows["gpu.webgpu.subgroup_sizes"]
        assert row.plan == "APPLY" and row.requested == expected
        assert r.env.webgpu_caps.subgroup_sizes == tuple(expected)
        mode = f"sg{expected[0]}-{expected[1]}"
        assert any(mode in f for f in flags(r.env, features))
        assert not any(mode in f for f in flags(r.env, G6))
        assert "subgroup_sizes" not in caps_doc(flags(r.env, features))
    for bad in ((128, 64), (8, 12), (4, 256)):
        with pytest.raises(ValidationError):
            WebGPUCaps(subgroup_sizes=bad)


def test_large_buffer_tiers_are_selected_only_with_the_new_driver():
    features = [*G6, "swiftshader_buffers"]
    result, rows = plan(pixel9a(), host(no_gpu(), features))
    assert result.env.webgpu_caps.limits == PIXEL_LIMITS
    assert caps_doc(flags(result.env, features))["limits"] == PIXEL_LIMITS
    for key in ("maxBufferSize", "maxStorageBufferBindingSize"):
        assert gpu.swiftshader_webgpu(features)["webgpu.limits"][key] == 0xFFFFFFFC
        assert gpu.swiftshader_webgpu(G6)["webgpu.limits"][key] == 1 << 30
        row = rows[f"gpu.webgpu.limits.{key}"]
        assert row.plan == "APPLY" and "out-of-memory" in row.reason


def test_pair_atomics_are_in_ext_mode_only_when_supported():
    features = [*G6, "swiftshader_atomic_vec2u"]
    r, rows = plan(pixel9a(), host(no_gpu(), features))
    assert r.env.webgpu_caps.features == sorted(PIXEL_FEATURES)
    assert "0184" in rows["gpu.webgpu.features"].reason
    env = BrowserEnvironmentConfig(webgpu_caps=WebGPUCaps(features=["atomic-vec2u-min-max"]))
    launch = set(features) & (emulation.NATIVE_FEATURES | emulation.GATED_FEATURES)
    assert "--lds-swiftshader=ext" in flags(env, launch)
    assert "--lds-swiftshader=ext" not in flags(env, G6)
