"""LDS-patched Chromium: the device's extensions SwiftShader lacks and MSAA with
2, 8 and 16 samples, in the real browser on LDS's software mode (--use-angle=swiftshader --enable-unsafe-swiftshader).

Patch 0025, feature swiftshader_ext (--lds-swiftshader=ext): SwiftShader really does dual-source blending
(WEBGL_blend_func_extended), 16-bit UNORM texel buffers (EXT_texture_norm16), SNORM colour attachments written and
blended (EXT_render_snorm), RGB9E5 ones (WEBGL_render_shared_exponent), and ANGLE's Vulkan backend the
first-vertex convention (WEBGL_provoking_vertex); the stock --enable-angle-features=enableParallelCompileAndLink
gives KHR_parallel_shader_compile. Feature swiftshader_msaa (behind --lds-swiftshader=limits): 2, 8 and 16 samples
at the standard sample locations: each count gives count + 1 coverage levels along an edge, gl_SamplePosition and
interpolateAtSample give the standard locations; 4 samples render as before. --lds-webgl-caps keeps the device's
extensions and sample counts. Without the modes (an inherited LDS_SWIFTSHADER_* included) SwiftShader is stock.
Launched directly with Playwright. Runs as a regular user (sandbox).
"""

import base64
import json

import pytest

from lds.runtime.browser import gpu
from tests.conftest import chrome_refuses, chromium_or_skip
from tests.integration.test_native_swiftshader import NATIVE, _features, run

pytestmark = [pytest.mark.chromium]
needs = {f: pytest.mark.skipif(f not in _features(), reason=f"no LDS Chromium build with {f}")
         for f in ("swiftshader_ext", "swiftshader_msaa")}  # fmt: skip
# Vulkan's standard sample locations (ANGLE renderer_utils.cpp kSamplePositions), per count
STANDARD = {
    1: [(0.5, 0.5)],
    2: [(0.75, 0.75), (0.25, 0.25)],
    4: [(0.375, 0.125), (0.875, 0.375), (0.125, 0.625), (0.625, 0.875)],
    8: [(0.5625, 0.3125), (0.4375, 0.6875), (0.8125, 0.5625), (0.3125, 0.1875), (0.1875, 0.8125), (0.0625, 0.4375),
        (0.6875, 0.9375), (0.9375, 0.0625)],
    16: [(0.5625, 0.5625), (0.4375, 0.3125), (0.3125, 0.625), (0.75, 0.4375), (0.1875, 0.375), (0.625, 0.8125),
         (0.8125, 0.6875), (0.6875, 0.1875), (0.375, 0.875), (0.5, 0.0625), (0.25, 0.125), (0.125, 0.75), (0.0, 0.5),
         (0.9375, 0.25), (0.875, 0.9375), (0.0625, 0.0)],
}  # fmt: skip

PROBE = r"""async () => {
  const out = {};
  const c = document.createElement('canvas'); c.width = 4; c.height = 4;
  const gl = c.getContext('webgl2', { antialias: false });
  out.ext1 = document.createElement('canvas').getContext('webgl').getSupportedExtensions();
  out.ext2 = gl.getSupportedExtensions();
  const err = () => { const e = gl.getError(); while (gl.getError()) {} return e; };
  const prog = (vs, fs) => {
    const p = gl.createProgram();
    for (const [t, s] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o);
      if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) return { error: gl.getShaderInfoLog(o) };
      gl.attachShader(p, o);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) return { error: gl.getProgramInfoLog(p) };
    gl.useProgram(p);
    return p;
  };
  const FULL = '#version 300 es\nvoid main() { vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); gl_Position = vec4(p, 0.0, 1.0); }';
  const tex = (internal, format, type) => {
    const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, internal, 4, 4, 0, format, type, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0);
    return { t, complete: gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE };
  };
  const solid = (v) => prog(FULL, `#version 300 es\nprecision highp float; out vec4 o; void main() { o = vec4(${v.join(', ')}); }`);
  const read = (Type, format, type) => { const b = new Type(4); gl.readPixels(1, 1, 1, 1, format, type, b); return Array.from(b); };
  { // o = c0 * c1 + dst * (1 - c1) onto white
    const e = gl.getExtension('WEBGL_blend_func_extended');
    if (e) {
      prog(FULL, '#version 300 es\n#extension GL_EXT_blend_func_extended : require\nprecision highp float;\n' +
        'layout(location = 0, index = 0) out vec4 c0; layout(location = 0, index = 1) out vec4 c1;\n' +
        'void main() { c0 = vec4(0.5, 0.25, 1.0, 1.0); c1 = vec4(0.5, 1.0, 0.0, 0.5); }');
      const { complete } = tex(gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE);
      gl.clearColor(1, 1, 1, 1); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND); gl.blendFunc(e.SRC1_COLOR_WEBGL, e.ONE_MINUS_SRC1_COLOR_WEBGL);
      gl.drawArrays(gl.TRIANGLES, 0, 3); gl.disable(gl.BLEND);
      out.blend_func_extended = { complete, max: gl.getParameter(e.MAX_DUAL_SOURCE_DRAW_BUFFERS_WEBGL),
                                  pixel: read(Uint8Array, gl.RGBA, gl.UNSIGNED_BYTE), error: err() };
    }
  }
  {
    const e = gl.getExtension('EXT_texture_norm16');
    if (e) {
      const { complete } = tex(e.RGBA16_EXT, gl.RGBA, gl.UNSIGNED_SHORT);
      solid([0.25, 0.5, 0.75, 1.0]); gl.drawArrays(gl.TRIANGLES, 0, 3);
      out.texture_norm16 = { complete, pixel: read(Uint16Array, gl.RGBA, gl.UNSIGNED_SHORT), error: err() };
    }
  }
  {
    const e = gl.getExtension('EXT_render_snorm'), n16 = gl.getExtension('EXT_texture_norm16');
    if (e) {
      const r8 = tex(gl.RGBA8_SNORM, gl.RGBA, gl.BYTE);
      solid([-0.5, 0.25, 1.0, -1.0]); gl.drawArrays(gl.TRIANGLES, 0, 3);
      const pixel = read(Int8Array, gl.RGBA, gl.BYTE);
      gl.clearColor(-0.25, -0.25, -0.25, -0.25); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
      solid([0.5, -0.5, 1.0, 0.0]); gl.drawArrays(gl.TRIANGLES, 0, 3); gl.disable(gl.BLEND);
      out.render_snorm = { complete: r8.complete, pixel, blended: read(Int8Array, gl.RGBA, gl.BYTE), error: err() };
      if (n16) {
        const r16 = tex(n16.RGBA16_SNORM_EXT, gl.RGBA, gl.SHORT);
        solid([-0.5, 0.25, 1.0, -1.0]); gl.drawArrays(gl.TRIANGLES, 0, 3);
        out.render_snorm16 = { complete: r16.complete, pixel: read(Int16Array, gl.RGBA, gl.SHORT), error: err() };
      }
    }
  }
  { // 0.25 cleared, (0.5, 0.25, 0.0625) added, read through a sampler
    const e = gl.getExtension('WEBGL_render_shared_exponent');
    if (e) {
      const src = tex(gl.RGB9_E5, gl.RGB, gl.FLOAT);
      gl.clearColor(0.25, 0.25, 0.25, 1); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
      solid([0.5, 0.25, 0.0625, 1.0]); gl.drawArrays(gl.TRIANGLES, 0, 3); gl.disable(gl.BLEND);
      tex(gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE);
      gl.bindTexture(gl.TEXTURE_2D, src.t);
      prog(FULL, '#version 300 es\nprecision highp float; uniform highp sampler2D s; out vec4 o; void main() { o = texelFetch(s, ivec2(gl_FragCoord.xy), 0); }');
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      out.render_shared_exponent = { complete: src.complete, pixel: read(Uint8Array, gl.RGBA, gl.UNSIGNED_BYTE), error: err() };
    }
  }
  { // a flat varying: first vertex red, last blue
    const e = gl.getExtension('WEBGL_provoking_vertex');
    prog('#version 300 es\nflat out vec4 v; void main() { vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); gl_Position = vec4(p, 0.0, 1.0); v = gl_VertexID == 0 ? vec4(1, 0, 0, 1) : gl_VertexID == 1 ? vec4(0, 1, 0, 1) : vec4(0, 0, 1, 1); }',
      '#version 300 es\nprecision highp float; flat in vec4 v; out vec4 o; void main() { o = v; }');
    tex(gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE);
    const draw = () => { gl.drawArrays(gl.TRIANGLES, 0, 3); return read(Uint8Array, gl.RGBA, gl.UNSIGNED_BYTE); };
    out.provoking_vertex = { last: draw() };
    if (e) {
      e.provokingVertexWEBGL(e.FIRST_VERTEX_CONVENTION_WEBGL);
      out.provoking_vertex.first = draw();
      out.provoking_vertex.query = gl.getParameter(e.PROVOKING_VERTEX_WEBGL) === e.FIRST_VERTEX_CONVENTION_WEBGL;
      e.provokingVertexWEBGL(e.LAST_VERTEX_CONVENTION_WEBGL);
      out.provoking_vertex.last_again = draw();
    }
    out.provoking_vertex.error = err();
  }
  {
    const e = gl.getExtension('KHR_parallel_shader_compile');
    if (e) {
      const p = solid([0, 1, 0, 1]);
      let done = false;
      for (let i = 0; i < 300 && !done; i++) {
        done = gl.getProgramParameter(p, e.COMPLETION_STATUS_KHR);
        if (!done) await new Promise(r => setTimeout(r, 10));
      }
      out.parallel_shader_compile = { completion_status: done, error: err() };
    }
  }
  // MSAA, each listed count: coverage levels along an edge rising across 256x1 (the capture page's probe), and per
  // sample (OES_sample_variables, OES_shader_multisample_interpolation) gl_SamplePosition and interpolateAtSample
  // of the pixel position, weighted by gl_SampleID / (count - 1) so the order counts too, resolved (averaged)
  out.msaa = { max: gl.getParameter(gl.MAX_SAMPLES), counts: {},
               rgba8: Array.from(gl.getInternalformatParameter(gl.RENDERBUFFER, gl.RGBA8, gl.SAMPLES)),
               depth: Array.from(gl.getInternalformatParameter(gl.RENDERBUFFER, gl.DEPTH24_STENCIL8, gl.SAMPLES)) };
  const sv = gl.getExtension('OES_sample_variables'), mi = gl.getExtension('OES_shader_multisample_interpolation');
  const target = (n, w, h, depth) => {
    const rb = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, n, gl.RGBA8, w, h);
    const fb = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb);
    if (depth) {
      const d = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, d);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, n, gl.DEPTH24_STENCIL8, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, d);
    }
    gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
    return { fb, samples: gl.getRenderbufferParameter(gl.RENDERBUFFER, gl.RENDERBUFFER_SAMPLES),
             complete: gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE };
  };
  const resolve = (src, w, h) => {
    const dst = target(0, w, h, false);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, src); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, dst.fb);
    gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fb);
    const b = new Uint8Array(4 * w * h); gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, b); return b;
  };
  const W = 256;
  const edge = prog('#version 300 es\nvoid main() { vec2 p[3] = vec2[3](vec2(-1.0, -1.25), vec2(1.0, 1.25), vec2(1.0, -5.0)); gl_Position = vec4(p[gl_VertexID], 0.0, 1.0); }',
    '#version 300 es\nprecision highp float; out vec4 o; void main() { o = vec4(1.0); }');
  const perSample = sv && mi ? prog('#version 300 es\n#extension GL_OES_shader_multisample_interpolation : require\nsample out vec2 p; void main() { vec2 q = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); gl_Position = vec4(q, 0.0, 1.0); p = (q * 0.5 + 0.5) * 4.0; }',
    '#version 300 es\n#extension GL_OES_sample_variables : require\n#extension GL_OES_shader_multisample_interpolation : require\nprecision highp float; sample in vec2 p; out vec4 o; void main() { float w = float(gl_SampleID) / float(gl_NumSamples - 1); o = vec4(gl_SamplePosition, fract(interpolateAtSample(p, gl_SampleID))) * w; }') : null;
  for (const n of [1, ...out.msaa.rgba8.slice().sort((a, b) => a - b)]) {
    const r = {};
    gl.useProgram(edge);
    const t = target(n === 1 ? 0 : n, W, 1, true);
    gl.viewport(0, 0, W, 1); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST); gl.drawArrays(gl.TRIANGLES, 0, 3); gl.disable(gl.DEPTH_TEST);
    const px = resolve(t.fb, W, 1);
    r.samples = t.samples; r.complete = t.complete;
    r.levels = new Set(Array.from({ length: W }, (_, i) => px[4 * i])).size;
    if (perSample && n > 1) {
      gl.useProgram(perSample);
      const s = target(n, 4, 4, false);
      gl.viewport(0, 0, 4, 4); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES, 0, 3);
      r.position = Array.from(resolve(s.fb, 4, 4).slice(4 * 5, 4 * 5 + 4));  // pixel (1, 1)
    }
    r.error = err();
    out.msaa.counts[n] = r;
  }
  return out;
}"""


def weighted(values: list[float]) -> float:
    """The resolved byte of per-sample values v_i * i / (n - 1) stored as bytes."""
    n = len(values)
    return sum(round(v * i / (n - 1) * 255) for i, v in enumerate(values)) / n


async def ext_probe(*args: str, env: dict[str, str] | None = None) -> dict:
    return await run(PROBE, *args, env=env)


@needs["swiftshader_ext"]
async def test_ext_mode_adds_the_device_extensions_and_each_one_works():
    t = gpu.table()
    stock = await ext_probe(env={"LDS_SWIFTSHADER_EXT": "1"})  # inherited: the GPU process unsets it
    ref = t["swiftshader"]
    assert set(stock["ext1"]) == set(ref["webgl.extensions"]) and set(stock["ext2"]) == set(ref["webgl2.extensions"])
    assert stock["provoking_vertex"] == {"last": [0, 0, 255, 255], "error": 0}  # Vulkan's last vertex, no switch
    res = await ext_probe("--lds-swiftshader=ext")
    gained = t["swiftshader_ext"]
    assert set(res["ext1"]) - set(stock["ext1"]) == set(gained["webgl.extensions"])
    assert set(res["ext2"]) - set(stock["ext2"]) == set(gained["webgl2.extensions"])
    assert set(stock["ext2"]) <= set(res["ext2"])  # nothing lost
    # dual-source: 0.5 * 0.5 + 1 * 0.5, 0.25 * 1 + 1 * 0, 1 * 0 + 1 * 1; alpha 1 * 0.5 + 1 * 0.5
    assert res["blend_func_extended"] == {"complete": True, "max": 1, "pixel": [191, 64, 255, 255], "error": 0}
    assert res["texture_norm16"] == {"complete": True, "pixel": [16384, 32768, 49151, 65535], "error": 0}
    # round(c * 127), blended in [-1, 1]: -0.25 is stored as -32 (-0.252), + (0.5, -0.5, 1, 0)
    assert res["render_snorm"] == {"complete": True, "pixel": [-64, 32, 127, -127], "blended": [32, -96, 95, -32],
                                   "error": 0}  # fmt: skip
    assert res["render_snorm16"] == {"complete": True, "pixel": [-16384, 8192, 32767, -32767], "error": 0}
    # 0.25 + (0.5, 0.25, 0.0625) = (0.75, 0.5, 0.3125), exact in RGB9E5
    assert res["render_shared_exponent"] == {"complete": True, "pixel": [191, 128, 80, 255], "error": 0}
    assert res["provoking_vertex"] == {"last": [0, 0, 255, 255], "first": [255, 0, 0, 255], "query": True,
                                       "last_again": [0, 0, 255, 255], "error": 0}  # fmt: skip
    assert "parallel_shader_compile" not in res and "parallel_shader_compile" not in stock


async def test_parallel_compile_is_the_stock_angle_feature():
    res = await ext_probe("--enable-angle-features=enableParallelCompileAndLink")
    gained = gpu.table()["swiftshader_parallel"]
    assert set(gained["webgl.extensions"]) <= set(res["ext1"]) and set(gained["webgl2.extensions"]) <= set(res["ext2"])
    assert res["parallel_shader_compile"] == {"completion_status": True, "error": 0}


@needs["swiftshader_ext"]
async def test_the_allow_list_keeps_the_device_extensions():
    ref = gpu.table()["swiftshader"]["webgl2.extensions"]
    keep = [*ref, "WEBGL_blend_func_extended", "EXT_texture_norm16"]  # a device without the other three
    caps = "--lds-webgl-caps=" + base64.b64encode(json.dumps({"ext2": keep}).encode()).decode()
    res = await ext_probe("--lds-swiftshader=ext", caps)
    assert set(res["ext2"]) == set(keep), sorted(set(res["ext2"]) ^ set(keep))
    assert res["blend_func_extended"]["pixel"] == [191, 64, 255, 255]
    assert "render_snorm" not in res and "first" not in res["provoking_vertex"]


@needs["swiftshader_msaa"]
async def test_msaa_with_2_8_and_16_samples_at_the_standard_locations():
    stock = await ext_probe(env={"LDS_SWIFTSHADER_LIMITS": "1"})
    assert stock["msaa"]["max"] == 4 and stock["msaa"]["rgba8"] == [4]
    res = await ext_probe("--lds-swiftshader=limits")
    m = res["msaa"]
    assert m["max"] == 16 and m["rgba8"] == m["depth"] == [16, 8, 4, 2], m
    assert gpu.table()["swiftshader_msaa"]["webgl2.samples"]["RGBA8"] == m["rgba8"]
    levels = {str(n): r["levels"] for n, r in m["counts"].items()}
    assert levels == gpu.table()["swiftshader_msaa"]["webgl2.msaa_levels"] == {"1": 2, "2": 3, "4": 5, "8": 9,
                                                                               "16": 17}  # fmt: skip
    for n, r in m["counts"].items():
        assert r["complete"] and r["error"] == 0 and r["samples"] == (0 if n == "1" else int(n)), (n, r)
        if n == "1":
            continue
        x, y = [p[0] for p in STANDARD[int(n)]], [p[1] for p in STANDARD[int(n)]]
        # gl_SamplePosition (x, y) and interpolateAtSample's fraction (x, y): the standard locations in their order
        for got, want in zip(r["position"], [weighted(x), weighted(y), weighted(x), weighted(y)], strict=True):
            assert abs(got - want) <= 1, (n, r["position"])
    # 4 samples are SwiftShader's own: the same levels and positions as stock
    assert res["msaa"]["counts"]["4"] == stock["msaa"]["counts"]["4"]


@needs["swiftshader_msaa"]
async def test_device_sample_counts_are_kept_by_lowering():
    caps = {"limits": {"MAX_SAMPLES": 8}, "samples": {"32856": [8, 4], "35056": [8, 4]}}  # RGBA8, DEPTH24_STENCIL8
    flag = "--lds-webgl-caps=" + base64.b64encode(json.dumps(caps).encode()).decode()
    m = (await ext_probe("--lds-swiftshader=limits", flag))["msaa"]
    assert m["max"] == 8 and m["rgba8"] == m["depth"] == [8, 4], m
    assert {n: r["levels"] for n, r in m["counts"].items()} == {"1": 2, "4": 5, "8": 9}


@pytest.mark.parametrize("value", ["ext,", "extensions", "limits,EXT", ",ext"])
def test_malformed_ext_modes_stop_the_browser(value):
    if "swiftshader_ext" not in _features():
        pytest.skip("this build lacks swiftshader_ext")
    chromium_or_skip()
    assert chrome_refuses(NATIVE, f"--lds-swiftshader={value}")
