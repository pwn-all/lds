"""LDS-patched Chromium, in the real browser on LDS's software mode
(--use-angle=swiftshader --enable-unsafe-swiftshader, as on a host without a GPU).

Patch 0026 (feature angle_shader_output, --lds-angle-shader-output=<hlsl|msl|essl>:<vendor>): a WebGL shader's
getTranslatedShaderSource is what Chrome's ANGLE backend of the device class returns (D3D11's INITIAL HLSL block,
Metal's MSL, OpenGL ES's ESSL), from ANGLE's own translator for that backend with the options that backend adds on
that vendor's GPUs; rendering stays on SwiftShader, pixel for pixel. Without the switch (an inherited
LDS_ANGLE_SHADER_OUTPUT included) it is SwiftShader's own: ANGLE Vulkan's SPIR-V dump.

Patch 0027 (feature swiftshader_render, --lds-swiftshader-render=math,filter<N>[floor]): SwiftShader's linear
filtering weights have N bits, rounded or truncated, as a GPU's sub-texel precision (stock: fp32), and its sin, cos,
tan, acos, exp2, log2 and pow have a GPU's few-ulp errors (stock sin and cos: 2^-12.6). The stock
--enable-angle-features=emulateDithering dithers RGB565, RGBA4 and RGB5_A1 targets as ANGLE does on Android. The
probes are the capture page's (capture/src/core/collect/gpu.ts): webgl.translated_shader, webgl.filtering,
webgl.math, webgl.dither. Launched directly with Playwright. Runs as a regular user (sandbox).
"""

import base64
import json

import pytest

from tests.conftest import chrome_refuses, chromium_or_skip
from tests.integration.test_native_swiftshader import NATIVE, _features, run

pytestmark = [pytest.mark.chromium]
needs = {f: pytest.mark.skipif(f not in _features(), reason=f"no LDS Chromium build with {f}")
         for f in ("angle_shader_output", "swiftshader_render", "swiftshader_math_modes")}  # fmt: skip

# The capture page's shader pair (gpu.ts TS_VS, TS_FS), drawn too: the pixels show what renders it.
SHADERS = r"""async () => {
  const c = document.createElement('canvas'); c.width = 8; c.height = 8;
  const gl = c.getContext('webgl2', { antialias: false, preserveDrawingBuffer: true });
  const ext = gl.getExtension('WEBGL_debug_shaders');
  const VS = '#version 300 es\nin vec4 p; uniform mat4 m; out vec2 v; void main() { v = p.xy * 0.5 + 0.5; gl_Position = m * p; }';
  const FS = '#version 300 es\nprecision mediump float; in vec2 v; uniform sampler2D t; out vec4 o;\n' +
    'void main() { o = texture(t, v) * vec4(v, sin(v.x * 3.0), 1.0); }';
  const p = gl.createProgram(), src = {};
  for (const [type, s, k] of [[gl.VERTEX_SHADER, VS, 'vertex'], [gl.FRAGMENT_SHADER, FS, 'fragment']]) {
    const o = gl.createShader(type); gl.shaderSource(o, s); gl.compileShader(o); gl.attachShader(p, o);
    src[k] = ext ? ext.getTranslatedShaderSource(o) : null;
  }
  gl.bindAttribLocation(p, 0, 'p'); gl.linkProgram(p); gl.useProgram(p);
  gl.uniformMatrix4fv(gl.getUniformLocation(p, 'm'), false, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 2, 2, 0, gl.RGBA, gl.UNSIGNED_BYTE,
    new Uint8Array([255, 255, 255, 255, 200, 100, 50, 255, 30, 60, 90, 255, 255, 0, 255, 255]));
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  const px = new Uint8Array(8 * 8 * 4); gl.readPixels(0, 0, 8, 8, gl.RGBA, gl.UNSIGNED_BYTE, px);
  return { listed: gl.getSupportedExtensions().includes('WEBGL_debug_shaders'), linked: gl.getProgramParameter(p, gl.LINK_STATUS),
           pixels: Array.from(px).join(','), ...src };
}"""

# The capture page's webgl.filtering, webgl.math and webgl.dither (gpu.ts), as one expression.
RENDER = r"""async () => {
  const prog = (gl, vs, fs) => {
    const p = gl.createProgram();
    for (const [t, s] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); gl.attachShader(p, o);
    }
    gl.bindAttribLocation(p, 0, 'p'); gl.linkProgram(p); gl.useProgram(p);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  };
  const QUAD = 'attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }';
  const out = {};
  { // webgl.filtering
    const W = 2048, c = document.createElement('canvas'); c.width = W; c.height = 1;
    const gl = c.getContext('webgl', { antialias: false });
    prog(gl, 'attribute vec2 p; varying highp float u; void main() { u = 0.5 + 0.25 * p.x; gl_Position = vec4(p, 0.0, 1.0); }',
      `precision highp float; varying highp float u; uniform highp sampler2D t; void main() {
      float v = texture2D(t, vec2(u, 0.5)).r;
      float q = min(floor(v * 65536.0 + 0.5), 65535.0); float hi = floor(q / 256.0);
      gl_FragColor = vec4(hi / 255.0, (q - hi * 256.0) / 255.0, 0.0, 1.0); }`);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 2, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([0, 0, 0, 255, 255, 255, 255, 255]));
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
      [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
    gl.viewport(0, 0, W, 1); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    const px = new Uint8Array(W * 4); gl.readPixels(0, 0, W, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    const q = Array.from({ length: W }, (_, i) => px[4 * i] * 256 + px[4 * i + 1]);
    const bits = Math.min(11, Math.round(Math.log2(Math.max(2, new Set(q).size - 1))));
    const bias = q.reduce((s, v, i) => s + v / 65536 - (i + 0.5) / W, 0) / W * 2 ** bits;
    out.filtering = { bits, rounding: bias < -0.25 ? 'floor' : 'nearest' };
    out.weights = q;
  }
  { // webgl.math
    const MATH = [
      ['sin', 'sin(x)', Math.sin, (i) => (i - 32) * 0.19634954 + 0.1],
      ['cos', 'cos(x)', Math.cos, (i) => (i - 32) * 0.19634954 + 0.1],
      ['tan', 'tan(x)', Math.tan, (i) => (i - 32) * 0.0490873 + 0.01],
      ['asin', 'asin(x)', Math.asin, (i) => (i - 31.5) / 32],
      ['acos', 'acos(x)', Math.acos, (i) => (i - 31.5) / 32],
      ['atan', 'atan(x)', Math.atan, (i) => (i - 32) * 0.5 + 0.03],
      ['exp', 'exp(x)', Math.exp, (i) => (i - 32) * 0.25 + 0.01],
      ['exp2', 'exp2(x)', (x) => 2 ** x, (i) => (i - 32) * 0.37 + 0.01],
      ['log', 'log(x)', Math.log, (i) => 0.03 + i * 1.37],
      ['log2', 'log2(x)', Math.log2, (i) => 0.03 + i * 1.37],
      ['pow', 'pow(x, 2.3)', (x) => x ** 2.3, (i) => 0.1 + i * 0.4],
      ['sqrt', 'sqrt(x)', Math.sqrt, (i) => 0.01 + i * 3.1],
      ['inversesqrt', 'inversesqrt(x)', (x) => 1 / Math.sqrt(x), (i) => 0.01 + i * 3.1],
      ['sin_large', 'sin(x)', Math.sin, (i) => 10 + i * 31.7],
    ];
    const gl = document.createElement('canvas').getContext('webgl2', { antialias: false });
    const N = 64, R = MATH.length, xs = new Float32Array(N * R);
    MATH.forEach(([, , , input], r) => { for (let i = 0; i < N; i++) xs[r * N + i] = input(i); });
    const body = MATH.map(([, expr], r) => `if (row == ${r}) y = ${expr};`).join(' ');
    prog(gl, '#version 300 es\nin vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }',
      `#version 300 es\nprecision highp float; precision highp int; uniform highp sampler2D xs; out vec4 o;
       void main() { ivec2 c = ivec2(gl_FragCoord.xy); int row = c.y; float x = texelFetch(xs, c, 0).r; float y = 0.0;
       ${body} uint b = floatBitsToUint(y);
       o = vec4(float(b & 255u), float((b >> 8) & 255u), float((b >> 16) & 255u), float(b >> 24)) / 255.0; }`);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.R32F, N, R, 0, gl.RED, gl.FLOAT, xs);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    const rb = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, rb); gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, N, R);
    gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb);
    gl.viewport(0, 0, N, R); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    const px = new Uint8Array(N * R * 4); gl.readPixels(0, 0, N, R, gl.RGBA, gl.UNSIGNED_BYTE, px);
    const ys = new Float32Array(px.buffer);
    out.math = {};
    MATH.forEach(([name, , ref], r) => {
      let worst = 0;
      for (let i = 0; i < N; i++) { const want = ref(xs[r * N + i]); worst = Math.max(worst, Math.abs(ys[r * N + i] - want) / Math.max(1, Math.abs(want))); }
      out.math[name] = Math.round(10 * Math.max(-25, Math.log2(worst))) / 10;
    });
  }
  { // webgl.dither
    const gl = document.createElement('canvas').getContext('webgl', { antialias: false });
    prog(gl, QUAD, 'precision highp float; void main() { float v = 0.25 + gl_FragCoord.x / 64.0 * (3.0 / 31.0); ' +
      'gl_FragColor = vec4(v, v * 0.5, 1.0 - v, 0.6); }');
    gl.viewport(0, 0, 64, 4);
    out.dither = {};
    for (const f of ['RGB565', 'RGBA4', 'RGB5_A1']) {
      const rb = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, rb); gl.renderbufferStorage(gl.RENDERBUFFER, gl[f], 64, 4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb);
      const read = (on) => { on ? gl.enable(gl.DITHER) : gl.disable(gl.DITHER); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        const px = new Uint8Array(64 * 4 * 4); gl.readPixels(0, 0, 64, 4, gl.RGBA, gl.UNSIGNED_BYTE, px); return px; };
      const plain = read(false), dithered = read(true);
      out.dither[f] = dithered.some((v, i) => v !== plain[i]);
    }
  }
  return out;
}"""

RENDERERS = {
    "hlsl:nvidia": "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)",
    "hlsl:intel": "ANGLE (Intel, Intel(R) UHD Graphics 620 (0x00005917) Direct3D11 vs_5_0 ps_5_0, D3D11)",
    "msl:apple": "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)",
    "essl:arm": "ANGLE (ARM, Mali-G715, OpenGL ES 3.2)",
}


def identity(renderer: str) -> str:
    """--lds-webgl-identity of a device with that renderer; debug_shaders keeps WEBGL_debug_shaders (patch 0006)."""
    doc = {"unmasked_vendor": "Google Inc.", "unmasked_renderer": renderer, "debug_shaders": True}
    return "--lds-webgl-identity=" + base64.b64encode(json.dumps(doc).encode()).decode()


_shaders: dict[tuple[str, ...], dict] = {}


async def shaders(*args: str, env: dict[str, str] | None = None) -> dict:
    key = (*args, json.dumps(env))
    if key not in _shaders:
        _shaders[key] = await run(SHADERS, *args, env=env)
    return _shaders[key]


@needs["angle_shader_output"]
async def test_translated_shaders_are_in_the_device_backends_language_while_swiftshader_renders():
    stock = await shaders(identity(RENDERERS["msl:apple"]))  # no switch: SwiftShader's own (ANGLE Vulkan)
    assert stock["listed"] and stock["linked"] and "SPIR-V" in stock["vertex"] and "SPIR-V" in stock["fragment"]
    for output, renderer in RENDERERS.items():
        got = await shaders(identity(renderer), f"--lds-angle-shader-output={output}")
        assert got["listed"] and got["linked"] and got["pixels"] == stock["pixels"], output  # rendering unchanged
        vs, fs = got["vertex"], got["fragment"]
        if output.startswith("hlsl"):  # ShaderD3D::getDebugInfo before a link: the INITIAL HLSL block
            assert vs.startswith("// INITIAL HLSL BEGIN\n\n") and vs.endswith("// INITIAL HLSL END\n\n\n\n// VERTEX SHADER END\n")
            assert fs.endswith("\n// FRAGMENT SHADER END\n") and "float4" in vs and "VS_OUTPUT" in vs, vs[:400]
            assert "Texture2D" in fs and "float4" in fs, fs[:400]
        elif output.startswith("msl"):
            assert "#include <metal_stdlib>" in vs and "vertex " in vs, vs[:400]
            assert "fragment " in fs and "metal::sin" in fs, fs[:400]
        else:
            assert vs.startswith("#version 300 es\n") and fs.startswith("#version 300 es\n"), (vs[:200], fs[:200])
            assert "mediump vec4" in fs and "_um" in vs, (vs[:400], fs[:400])  # ANGLE's renamed uniforms
        # deterministic: a second browser gives the same text
        again = await run(SHADERS, identity(renderer), f"--lds-angle-shader-output={output}")
        assert (again["vertex"], again["fragment"]) == (vs, fs), output


@needs["angle_shader_output"]
async def test_the_vendor_changes_the_translation_as_angles_workarounds_do():
    """NVIDIA's D3D11 vertex shaders skip constant register 0 (skipVSConstantRegisterZero), Intel's do not."""
    nvidia = await shaders(identity(RENDERERS["hlsl:nvidia"]), "--lds-angle-shader-output=hlsl:nvidia")
    intel = await shaders(identity(RENDERERS["hlsl:intel"]), "--lds-angle-shader-output=hlsl:intel")
    assert nvidia["vertex"] != intel["vertex"]
    assert "register(c1)" in nvidia["vertex"] and "register(c0)" in intel["vertex"], (nvidia["vertex"], intel["vertex"])


@needs["angle_shader_output"]
async def test_an_inherited_shader_output_changes_nothing():
    """The GPU process unsets LDS_ANGLE_SHADER_OUTPUT without the switch: a value from the browser's environment
    never reaches ANGLE."""
    stock = await shaders(identity(RENDERERS["msl:apple"]))
    inherited = await shaders(identity(RENDERERS["msl:apple"]), env={"LDS_ANGLE_SHADER_OUTPUT": "msl:apple"})
    assert inherited["vertex"] == stock["vertex"] and "SPIR-V" in inherited["vertex"]


@pytest.mark.parametrize("value", ["hlsl", "glsl:nvidia", "msl:Apple", "spirv:arm", "essl:arm,x"])
def test_malformed_shader_outputs_stop_the_browser(value):
    if "angle_shader_output" not in _features():
        pytest.skip("this build lacks angle_shader_output")
    chromium_or_skip()
    assert chrome_refuses(NATIVE, f"--lds-angle-shader-output={value}")


_render: dict[tuple[str, ...], dict] = {}


async def render(*args: str, env: dict[str, str] | None = None) -> dict:
    key = (*args, json.dumps(env))
    if key not in _render:
        _render[key] = await run(RENDER, *args, env=env)
    return _render[key]


@needs["swiftshader_render"]
async def test_filtering_weights_have_the_requested_bits():
    stock = await render()
    assert stock["filtering"] == {"bits": 11, "rounding": "nearest"}  # fp32 weights: finer than 2048 positions show
    for spec, bits, rounding in (("filter8", 8, "nearest"), ("filter8floor", 8, "floor"), ("filter6", 6, "nearest")):
        got = await render(f"--lds-swiftshader-render={spec}")
        assert got["filtering"] == {"bits": bits, "rounding": rounding}, (spec, got["filtering"])
        step = 65536 >> bits  # every weight a multiple of 2^-bits: the sample of texels 0 and 255 at that step
        assert all(q % step == 0 or q == 65535 for q in got["weights"]), spec
        assert len(set(got["weights"])) in (2**bits, 2**bits + 1), spec


@needs["swiftshader_render"]
async def test_math_has_a_gpus_errors():
    stock, gpu_math = (await render())["math"], (await render("--lds-swiftshader-render=math"))["math"]
    print("math stock", stock, "\nmath gpu", gpu_math)
    assert stock["sin"] > -14 and stock["cos"] > -14 and stock["acos"] > -15  # SwiftShader's own: 2^-12.6, 2^-14.4
    for f in ("sin", "cos", "acos"):  # a few ulp, as GPUs (measured: 2^-20.5, 2^-21.7, 2^-22.7)
        assert gpu_math[f] <= -20, (f, gpu_math[f])
    assert gpu_math["tan"] < stock["tan"] - 5  # sin / cos
    for f in ("asin", "atan", "exp", "exp2", "log", "log2", "pow", "sqrt", "inversesqrt"):  # accurate already
        assert gpu_math[f] == stock[f] and stock[f] <= -20, f
    assert abs(gpu_math["sin_large"] - stock["sin_large"]) < 1  # the same fp32 range reduction, as GPUs have


@needs["swiftshader_math_modes"]
async def test_math_modes_an_apple_gpus_reduction_and_a_malis_tan():
    """math_precise: sin, cos and tan to about 2^-24, large inputs too (an M4: sin 2^-23.7, tan 2^-22.9, sin_large
    2^-23.2); tan_rcp12: tan with a 12-bit reciprocal (a Mali: 2^-11.9). Measured: -24.4, -24.4, -22.9,
    -24.1; tan -12.1."""
    precise = (await render("--lds-swiftshader-render=math_precise"))["math"]
    assert precise["sin"] <= -23.5 and precise["cos"] <= -23.5 and precise["tan"] <= -22, precise
    assert precise["sin_large"] <= -23, precise  # the GPU's own reduction, not fp32's (-13)
    coarse = (await render("--lds-swiftshader-render=math,tan_rcp12"))["math"]
    assert -13 <= coarse["tan"] <= -11.5 and coarse["sin"] <= -20, coarse


@needs["swiftshader_render"]
async def test_dithering_and_an_inherited_render_value():
    stock = await render()
    assert stock["dither"] == dict.fromkeys(("RGB565", "RGBA4", "RGB5_A1"), False)
    dithered = await render("--enable-angle-features=emulateDithering")  # stock ANGLE, as on Android
    assert dithered["dither"] == dict.fromkeys(("RGB565", "RGBA4", "RGB5_A1"), True)
    inherited = await render(env={"LDS_SWIFTSHADER_RENDER": "math,filter8"})  # the GPU process unsets it
    assert inherited["math"] == stock["math"] and inherited["filtering"] == stock["filtering"]


@pytest.mark.parametrize("value", ["filter", "filter0", "filter17", "filter8,filter6", "Math", "dither"])
def test_malformed_render_values_stop_the_browser(value):
    if "swiftshader_render" not in _features():
        pytest.skip("this build lacks swiftshader_render")
    chromium_or_skip()
    assert chrome_refuses(NATIVE, f"--lds-swiftshader-render={value}")
