"""Safari GPU switches on the prefix's software renderer."""

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, with_values

FEATURES = {"webgpu", "webgpu_caps", "webgpu_swiftshader", "webgl_swiftshader", "safari_gpu"}


def test_safari_gpu_capture_and_version():
    doc = with_values(
        iphone_doc(),
        **{
            "platform.os_version": "27.2",
            "browser.version": "27.2",
            "gpu.extra_parameters": {"UNIFORM_BUFFER_OFFSET_ALIGNMENT": 32},
            "gpu.webgl.extension_parameters": {
                "webgl.core.ALIASED_POINT_SIZE_RANGE": [1, 255],
                "webgl2.core.MAX_TEXTURE_LOD_BIAS": 12,
            },
            "gpu.webgpu.wgsl_features": ["subgroup_id", "subgroup_uniformity"],
        },
    )
    device = engines.webkit_device(docs_of(doc))
    caps = {"limits": {"maxBindGroups": 7, "minUniformBufferOffsetAlignment": 64}}
    args = webkit.engine_env({"webgpu_caps": caps}, device=device, features=FEATURES)
    assert args["LDS_SAFARI_GPU"] == "ios"
    assert args["LDS_SWIFTSHADER_UBO"] == "32"
    assert args["LDS_SAFARI_POINT_SIZE"] == "255"
    assert args["LDS_SAFARI_LOD_BIAS"] == "12"
    assert args["LDS_SAFARI_WGSL_SUBGROUPS"] == "1"
    assert args["LDS_WEBGPU_LIMITS"] == (
        "maxBindGroups=7,maxDynamicUniformBuffersPerPipelineLayout=65535,minUniformBufferOffsetAlignment=64"
    )
    for profile, have in (({}, FEATURES), (device, FEATURES - {"safari_gpu"})):
        args = webkit.engine_env({}, device=profile, features=have)
        assert not {"LDS_SAFARI_GPU", "LDS_SWIFTSHADER_UBO", "LDS_SAFARI_WGSL_SUBGROUPS"} & args.keys()


def test_safari_gpu_defaults():
    for profile, dynamic in (({"safari272": "ios"}, 65535), ({"safari272": "mac", "safari27": "mac"}, 44)):
        args = webkit.engine_env({}, device=profile, features=FEATURES)
        assert ("LDS_SAFARI_WGSL_SUBGROUPS" in args) == ("safari27" in profile)
        assert args["LDS_SWIFTSHADER_UBO"] == "16"
        assert f"maxDynamicUniformBuffersPerPipelineLayout={dynamic}," in args["LDS_WEBGPU_LIMITS"]


def test_webkit_subgroup_widths_require_the_new_driver():
    have = FEATURES | {"swiftshader_subgroups"}
    profile = {"safari272": "mac", "safari27": "mac"}
    env = {"webgpu_caps": {"subgroup_sizes": [16, 32]}}
    key = "LDS_SWIFTSHADER_SUBGROUPS"
    assert webkit.engine_env(env, device=profile, features=have)[key] == "16-32"
    assert webkit.engine_env({}, device=profile, features=have)[key] == "32-32"
    assert key not in webkit.engine_env(env, device=profile, features=FEATURES)
    assert key not in webkit.engine_env({"webgpu": "disabled"}, device=profile, features=have)


def test_webkit_buffer_tiers_are_mac_only():
    for platform, enabled in (("mac", True), ("ios", False)):
        device = {"safari272": platform}
        features = FEATURES | {"swiftshader_buffers"}
        key = "LDS_SWIFTSHADER_BUFFERS"
        assert webkit.engine_env({}, device=device, features=features).get(key) == ("mac" if enabled else None)
        assert key not in webkit.engine_env({}, device=device, features=FEATURES)


def test_webkit_compares_only_captured_subgroup_sizes():
    from tests.unit.test_devicelab_engines import LabProfileCreate, by_parameter, env_of, host, resolve

    features = frozenset(FEATURES | {"swiftshader_subgroups"})
    key = "gpu.webgpu.subgroup_sizes"
    for version, widths in [("27.2", {}), ("27.3", {"subgroup_min_size": 32, "subgroup_max_size": 32})]:
        doc = iphone_doc(
            **{
                "platform.os_version": version,
                "browser.version": version,
                "gpu.webgpu.available": True,
                "gpu.webgpu.adapter": {"vendor": "apple", **widths},
            }
        )
        profile = LabProfileCreate(name="p", source_snapshot_id="s1")
        result = resolve(profile, {"s1": doc}, host(webkit_features=features))
        env = env_of(result)
        assert env["webgpu_caps"]["subgroup_sizes"] == [32, 32]
        expect = engines.webkit_expectations(docs_of(doc))
        assert expect[key] == ([32, 32] if widths else None)
        for seen in ([32, 32], [4, 4]) if widths else (None,):
            rows = by_parameter(engines._report(result.rows, env, expect, {key: seen}, {}, features=features))
            if widths:
                assert rows[key]["result"] == ("APPLIED" if seen == [32, 32] else "MISMATCH")
            else:
                assert key not in rows
