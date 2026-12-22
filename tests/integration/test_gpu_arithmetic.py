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
COMPUTE = COMPUTE[: COMPUTE.index("\n}\n") + 3]  # the function alone
EXTRA = r"""
function unequal(gl) {
    const p = gl.createProgram();
    for (const [type, text] of [
        [gl.VERTEX_SHADER, 'void main(){ gl_Position=vec4(gl_VertexID==1?3.:-1.,gl_VertexID==2?3.:-1.,0.,1.); }'],
        [gl.FRAGMENT_SHADER, 'precision highp float; uniform float a,b; out vec4 c;' +
        'void main(){float x=gl_FragCoord.x*exp2(-24.); c=vec4(( ((a+x)-b)*16777216.+2.)/4.,0.,0.,1.);}']]) {
        const s = gl.createShader(type);
        gl.shaderSource(s, '#version 300 es\n'+text);
        gl.compileShader(s);
        gl.attachShader(p,s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p));
    gl.useProgram(p);
    gl.uniform1f(gl.getUniformLocation(p,'a'), 1);
    gl.uniform1f(gl.getUniformLocation(p,'b'), 1+2**-23);
    gl.disable(gl.DITHER);
    gl.drawArrays(gl.TRIANGLES,0,3);
    const rgba = new Uint8Array(16);
    gl.readPixels(0,0,4,1,gl.RGBA,gl.UNSIGNED_BYTE,rgba);
    return Array.from(rgba.filter((_,i) => i%4 === 0));
}
function fusedMod(f) {
    const start = 64*f.functions.indexOf('mod(x, 0.7)');
    const values = new Float32Array(Uint8Array.from(atob(f.highp), c=>c.charCodeAt(0)).buffer);
    const divisor = Math.fround(.7);
    return start >= 0 && values.slice(start,start+64).every((v,i) => {
        const x = Math.fround((i-31.5)*Math.fround(.6100001));
        return v === Math.fround(x-Math.floor(Math.fround(x/divisor))*divisor);
    });
}
"""
SCRIPT = f"""
const b64 = data => btoa(String.fromCharCode(...data)), limit = p => p;
{FLOAT}
{COMPUTE}
{EXTRA}
const f = await floatBits(), gl = document.createElement('canvas').getContext('webgl2');
return JSON.stringify({{special:f.special, same:f.mediump === f.highp,
    unequal:unequal(gl), mod:fusedMod(f),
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
    assert out["unequal"] == [32, 96, 159, 223] and out["mod"]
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
        env={"LDS_SAFARI_GPU": "ios"},
    )
    check_apple(json.loads(out), False)


@pytest.mark.chromium
@pytest.mark.skipif("mali_shader_arithmetic" not in _features(), reason="needs Mali arithmetic")
async def test_chromium_mali_arithmetic():
    raw = await run(
        f"async () => {{ {SCRIPT} }}",
        "--lds-swiftshader=mali,fp16,ext",
        "--lds-swiftshader-render=math,tan_rcp12",
        "--lds-webgpu-software",
        "--use-webgpu-adapter=swiftshader",
        "--unsafely-treat-insecure-origin-as-secure=http://lds.test",
    )
    out = json.loads(raw)
    sp = out["special"]
    assert sp["z / z"] == "7fc40000"
    assert sp["sqrt(-o)"] == sp["log(-o)"] == sp["pow(z, z)"] == "7ff00000"
    assert sp["intBitsToFloat(int(1.0e20 * o))"] == "7fffffff"
    assert sp["intBitsToFloat(int(z / z))"] == sp["intBitsToFloat(7 / int(z))"] == "00000000"
    assert sp["intBitsToFloat(7 % int(z))"] == "00000007"
    assert sp["dFdx(gl_FragCoord.x * gl_FragCoord.x)"] == "c4a68800"
    assert sp["dFdy(gl_FragCoord.x * gl_FragCoord.y)"] == "00000000"
    assert list(out["bits"].values()) == [10, 10, 23] * 2
    compute = out["compute"]
    assert compute["u.z * 0.01"] == sp["d * o"] == "000116c2"
    assert compute["u.x * u.x + u.y"] == compute["fma(u.x, u.x, u.y)"] == "28800000"


@pytest.mark.chromium
@pytest.mark.skipif("mali_vulkan_shaders" not in _features(), reason="needs Mali shader translation")
async def test_mali_vulkan_translations():
    script = r"""async () => {
      const gl = document.createElement('canvas').getContext('webgl2');
      const ext = gl.getExtension('WEBGL_debug_shaders');
      async function translate(type, src) {
        const s = gl.createShader(type);
        gl.shaderSource(s, src);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s));
        const text = ext.getTranslatedShaderSource(s);
        const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
        return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
      }
      return await Promise.all([
        translate(gl.VERTEX_SHADER, '#version 300 es\nin vec4 p; uniform mat4 m; out vec2 v; ' +
          'void main() { v = p.xy * 0.5 + 0.5; gl_Position = m * p; }'),
        translate(gl.FRAGMENT_SHADER, '#version 300 es\nprecision mediump float; in vec2 v; ' +
          'uniform sampler2D t; out vec4 o;\nvoid main() { o = texture(t, v) * vec4(v, sin(v.x * 3.0), 1.0); }'),
        translate(gl.FRAGMENT_SHADER, '#version 300 es\nprecision mediump float; in vec2 v; ' +
          'uniform sampler2D t; uniform int n; out vec4 o;\nvoid main() { vec4 c = texture(t, v); ' +
          'for (int i = 0; i < n; i++) c = c * 0.5 + vec4(v, sin(v.x * 3.0), 1.0) / float(i % 3 + 1); ' +
          'if (c.x < 0.0) discard; o = pow(abs(c), vec4(2.2)); }')
      ]);
    }"""
    result = await run(
        script,
        "--lds-swiftshader=mali,fp16,ext",
        "--enable-angle-features=emulateDithering",
        "--unsafely-treat-insecure-origin-as-secure=http://lds.test",
    )
    assert result == [
        "8cd77912eeaf912fd6fc9e443968c690b47cd47304117e03d86db90d28e91785",
        "9b98591bbd20173f2f9903ee8314434b2f8c5eabb68ea7dc2f2e46a317a797e7",
        "cd0dca9e5031b6752595b978a7962c3ea2756e21ac7f3bfc3e3649016d3fc6ca",
    ]


@pytest.mark.chromium
@pytest.mark.skipif("mali_rasterization" not in _features(), reason="needs Mali rasterization")
@pytest.mark.parametrize("mode", ["apple", "mali"])
async def test_line_coverage_and_subpixel_edges(mode):
    script = r"""() => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 64;
      const gl = canvas.getContext('webgl2', {antialias:false});
      const p = gl.createProgram();
      for (const [type, text] of [
          [gl.VERTEX_SHADER, 'layout(location=0) in vec2 p;void main(){gl_Position=vec4(p,0.,1.);}'],
          [gl.FRAGMENT_SHADER, 'precision highp float;out vec4 c;void main(){c=vec4(1.);}']]) {
        const s = gl.createShader(type);
        gl.shaderSource(s, '#version 300 es\n' + text);
        gl.compileShader(s);
        gl.attachShader(p, s);
      }
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p,gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p));
      gl.useProgram(p);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.enableVertexAttribArray(0);
      function column(mode, coords, x) {
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(coords.map(v=>v/32-1)), gl.STATIC_DRAW);
        gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.drawArrays(mode, 0, coords.length/2);
        const px = new Uint8Array(256);
        gl.readPixels(x, 0, 1, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
        return px.filter((_, i) => i%4===0);
      }
      const widths = [1,3,8,40,4095.9375].map(w => {
        gl.lineWidth(w);
        return column(gl.LINES, [8,32,56,32], 32).filter(x=>x===255).length;
      });
      const edges = [16.501,16.503,16.52,16.54].map(x=>column(gl.TRIANGLES, [x,0,48,0,x,64],16)[16]);
      return [Array.from(gl.getParameter(gl.ALIASED_LINE_WIDTH_RANGE)),gl.getParameter(gl.SUBPIXEL_BITS),
              widths,edges,gl.getError()];
    }"""
    out = await run(script, f"--lds-swiftshader={mode}")
    if mode == "mali":
        assert out == [[1, 4095.9375], 8, [1, 3, 8, 40, 64], [255, 0, 0, 0], 0]
    else:
        assert out == [[1, 1], 4, [1] * 5, [255, 255, 255, 0], 0]


@pytest.mark.chromium
@pytest.mark.skipif("shader_arithmetic" not in _features(), reason="needs SwiftShader arithmetic")
async def test_generic_and_unclassified_arithmetic():
    script = f"""async () => {{
      const b64 = data => btoa(String.fromCharCode(...data));
      {FLOAT}
      return (await floatBits()).special;
    }}"""
    inherited = {"LDS_GPU_ARITHMETIC": "apple"}
    stock = await run(script, env=inherited)
    generic = await run(script, "--lds-swiftshader=generic", env=inherited)
    assert stock["pow(-2.0 * o, 2.0 * o)"] == "40800000"
    assert generic["log(z)"] == "ff800000"
    assert generic["pow(-2.0 * o, 2.0 * o)"] == generic["sqrt(-o)"] == "7fc00000"


@pytest.mark.usefixtures("webkit_engine")
def test_webkit_unclassified_arithmetic(url, monkeypatch):  # noqa: F811
    needs("shader_arithmetic", "SwiftShader arithmetic")
    monkeypatch.setenv("LDS_GPU_ARITHMETIC", "apple")
    script = f"""const b64 = data => btoa(String.fromCharCode(...data));
        {FLOAT}
        return JSON.stringify((await floatBits()).special);"""
    stock = page(url, script, {"webgl": "swiftshader"}, {"safari272": "mac"})
    assert stock["pow(-2.0 * o, 2.0 * o)"] == "40800000"
