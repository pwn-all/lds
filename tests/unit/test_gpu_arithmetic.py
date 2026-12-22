"""The software GPU's arithmetic follows the captured adapter in both launchers."""

import pytest

from lds.runtime import webkit
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig

FEATURES = frozenset({"shader_arithmetic", "webgpu_swiftshader", "webgl_swiftshader"})


@pytest.mark.parametrize(
    "identity, expected",
    [
        ({"webgpu": {"vendor": "apple", "architecture": "metal-3"}}, "apple"),
        ({"unmasked_renderer": "Apple GPU"}, "apple"),
        ({"webgpu": {"vendor": "arm", "architecture": "valhall"}}, "mali"),
        ({"unmasked_renderer": "ANGLE (ARM, Mali-G78, Vulkan)"}, "mali"),
        ({"webgpu": {"vendor": "intel"}, "unmasked_renderer": "Apple GPU"}, "generic"),
        ({"unmasked_renderer": "Adreno (TM) 740"}, "generic"),
        ({"unmasked_renderer": "SwiftShader Device (Subzero)"}, None),
        ({"mode": "masked"}, None),
        ({"mode": "host"}, None),
    ],
)
def test_gpu_class(identity, expected):
    data = {"mode": "device", **identity}
    env = BrowserEnvironmentConfig(webgl="swiftshader", webgl_identity=data)
    flags = emulation.swiftshader_flags(env, FEATURES)
    assert flags == ([f"--lds-swiftshader={expected}"] if expected else [])
    opts = webkit.engine_env(env.model_dump(), features=FEATURES)
    assert opts.get("LDS_GPU_ARITHMETIC") == expected


def test_no_arithmetic_without_a_software_device_or_build_support():
    identity = {"mode": "device", "unmasked_renderer": "Apple GPU"}
    env = BrowserEnvironmentConfig(webgl="swiftshader", webgl_identity=identity)
    assert emulation.swiftshader_flags(env, frozenset()) == []
    assert emulation.swiftshader_flags(env.model_copy(update={"webgl": "gpu"}), FEATURES) == []
    assert emulation.swiftshader_flags(env.model_copy(update={"host_classes": ["webgl"]}), FEATURES) == []
    assert "LDS_GPU_ARITHMETIC" not in webkit.engine_env({}, features=FEATURES)
    assert "LDS_GPU_ARITHMETIC" not in webkit.engine_env(env.model_dump(), features=FEATURES - {"shader_arithmetic"})
    opts = webkit.engine_env({}, device={"gpu_identity": identity}, features=FEATURES)
    assert opts["LDS_GPU_ARITHMETIC"] == "apple"


def test_mali_uses_half_precision_with_no_platform_override():
    env = BrowserEnvironmentConfig(
        webgl="swiftshader", webgl_identity={"mode": "device", "webgpu": {"vendor": "arm", "architecture": "valhall"}}
    )
    assert "--lds-swiftshader=mali,fp16" in emulation.swiftshader_flags(env, FEATURES | {"swiftshader_fp16"})
    features = FEATURES | {"swiftshader_fp16", "swiftshader_ext", "mali_vulkan_shaders"}
    assert "--lds-swiftshader=mali,fp16,ext" in emulation.swiftshader_flags(env, features)
