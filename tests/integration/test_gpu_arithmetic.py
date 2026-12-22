"""Run the same WebGL and WebGPU arithmetic on the two software Vulkan paths."""

import json
from pathlib import Path

import pytest

from lds.runtime import webkit
from tests.integration.test_native_swiftshader import PRECISION, _features, run
from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

SOURCE = (Path(__file__).parents[2] / "capture/src/core/collect/deep/gpu.js").read_text()
FLOAT = SOURCE[SOURCE.index("async function floatBits()") : SOURCE.index("/** WebGPU:")]
COMPUTE = SOURCE[SOURCE.index("async function computeBits()") :]
SCRIPT = f"""
const b64 = data => btoa(String.fromCharCode(...data)), limit = p => p;
{FLOAT}
{COMPUTE}
const f = await floatBits(), gl = document.createElement('canvas').getContext('webgl2');
return JSON.stringify({{special:f.special, same:f.mediump === f.highp,
    bits:({PRECISION})().computed, compute:await computeBits(),
    lines:Array.from(gl.getParameter(gl.ALIASED_LINE_WIDTH_RANGE)), grid:gl.getParameter(gl.SUBPIXEL_BITS)}});
"""
APPLE = {"mode": "device", "unmasked_renderer": "Apple GPU"}


def check_apple(out, safari):
    special = out["special"]
    assert special["z / z"] == "3f800000"
    assert special["sqrt(-o)"] == special["pow(z, z)"] == "7fc00000"
    assert special["log(z)"] == "ff800000"
    assert special["intBitsToFloat(int(1.0e20 * o))"] == "7fffff80"
    assert special["intBitsToFloat(7 / int(z))"] == "00000007"
    assert special["dFdy(gl_FragCoord.x * gl_FragCoord.y)"] == "42160000"
    assert out["same"] and list(out["bits"].values()) == [32] * 6
    assert out["lines"] == [1, 1] and out["grid"] == 4
    compute = out["compute"]
    assert compute["u.w / u.w"] == "7fc00000"
    assert compute["sqrt(-u.x)"] == ("00000000" if safari else "7fc00000")
    assert compute["pow(u.w, u.w)"] == ("3f800000" if safari else "7fc00000")
    assert compute["fma(u.x, u.x, u.y)"] == "28800000"
    assert compute["u.x * u.x + u.y"] == "00000000"


@pytest.mark.usefixtures("webkit_engine")
def test_webkit_apple_arithmetic(url):  # noqa: F811
    needs("shader_arithmetic", "SwiftShader arithmetic")
    assert "safari_gpu" in webkit.features()
    env = {"webgl": "swiftshader", "webgl_identity": APPLE, "webgpu": "gpu"}
    check_apple(page(url, SCRIPT, env, {"safari272": "mac", "webgpu": True}), True)


@pytest.mark.chromium
@pytest.mark.skipif("shader_arithmetic" not in _features(), reason="needs SwiftShader arithmetic")
async def test_chromium_apple_arithmetic():
    out = await run(
        f"async () => {{ {SCRIPT} }}",
        "--lds-swiftshader=apple,ext",
        "--lds-swiftshader-render=math_precise",
        "--lds-webgpu-software",
        "--use-webgpu-adapter=swiftshader",
        "--unsafely-treat-insecure-origin-as-secure=http://lds.test",
    )
    check_apple(json.loads(out), False)
