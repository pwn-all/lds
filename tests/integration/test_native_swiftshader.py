"""LDS-patched Chromium: SwiftShader as the device's GPU class, in the real
browser on LDS's software mode (--use-angle=swiftshader --enable-unsafe-swiftshader, as on a host without a GPU).

Patch 0023 (feature swiftshader_limits, --lds-swiftshader=limits): SwiftShader reports the limits this build really
supports (gpu_buckets.json "swiftshader_limits"), and pages can use them: a renderbuffer 32768 wide drawn at its far
end, the last texel of a 32768-wide texture, of a 16384 3D texture and of layer 4095, 16 uniform blocks per stage,
indices above 2^30; --lds-webgl-caps lowers them to a device's. Patch 0024: --lds-swiftshader=fp16 rounds every
mediump/lowp result to binary16 (feature swiftshader_fp16), exactly as a binary16 GPU's arithmetic for +, -, *;
the stock --disable-angle-features=enablePrecisionQualifiers computes them as highp, and ANGLE then reports them so
(feature angle_precision_highp). The GPU 2D canvas runs on SwiftShader and takes binary16; the CPU canvas
does not. Both modes keep eight draw buffers and eight pixel local storage planes on SwiftShader.
Launched directly with Playwright. Runs as a regular user (sandbox).
"""

import json
import os
from pathlib import Path

import pytest

from lds.runtime.browser import gpu
from tests.conftest import NATIVE_CHROME, chrome_refuses, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
# LDS's mode on a host without a GPU (emulation.chromium_flags): Ganesh on ANGLE rasters, where Windows' and macOS'
# Chrome would use Graphite on Dawn over the host's GPU
SOFTWARE = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-features=SkiaGraphite"]


def _features() -> list[str]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())["features"]
    except (OSError, ValueError, KeyError):
        return []


pytestmark = [pytest.mark.chromium]
needs = {f: pytest.mark.skipif(f not in _features(), reason=f"no LDS Chromium build with {f}")
         for f in ("swiftshader_limits", "swiftshader_fp16", "angle_precision_highp")}  # fmt: skip

# What SwiftShader reports and what pages can really do with it (WebGL2).
LIMITS = r"""() => {
  const out = {};
  const c = document.createElement('canvas'); c.width = 4; c.height = 4;
  const gl = c.getContext('webgl2', { antialias: false });
  const err = () => { const e = gl.getError(); while (gl.getError()) {} return e; };
  const NAMES = ['MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE', 'MAX_3D_TEXTURE_SIZE',
    'MAX_ARRAY_TEXTURE_LAYERS', 'MAX_VERTEX_UNIFORM_BLOCKS', 'MAX_FRAGMENT_UNIFORM_BLOCKS', 'MAX_COMBINED_UNIFORM_BLOCKS',
    'MAX_UNIFORM_BUFFER_BINDINGS', 'MAX_ELEMENT_INDEX'];
  out.limits = {};
  for (const n of NAMES) out.limits[n] = gl.getParameter(gl[n]);
  out.limits.MAX_VIEWPORT_DIMS = Array.from(gl.getParameter(gl.MAX_VIEWPORT_DIMS));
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
  const target = (w, h) => {
    gl.bindRenderbuffer(gl.RENDERBUFFER, gl.createRenderbuffer());
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, w, h);
    gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, gl.getParameter(gl.RENDERBUFFER_BINDING));
    return gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
  };
  const px = (x, y) => { const b = new Uint8Array(4); gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, b); return Array.from(b); };
  { // a renderbuffer as wide as reported, drawn at its far end through a viewport there; patch 0023's
    // swiftshader_viewport reports 65536 but draws at most SwiftShader's 16384 (ContextVk's corrected viewport)
    const W = out.limits.MAX_RENDERBUFFER_SIZE, V = Math.min(out.limits.MAX_VIEWPORT_DIMS[0], 16384);
    err();
    const complete = target(W, 2);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    prog(FULL, '#version 300 es\nprecision highp float; out vec4 o; void main() { o = vec4(1.0, 0.0, 0.0, 1.0); }');
    gl.viewport(W - V, 0, V, 2);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    out.renderbuffer = { complete, last: px(W - 1, 1), first: px(W - V, 0), outside: W > V ? px(W - V - 1, 0) : null,
                         error: err(), above: (target(W + 1, 1), err()) };
  }
  const sample = (kind, fetch, sampled) => {
    target(1, 1); gl.viewport(0, 0, 1, 1);
    const p = prog(FULL, `#version 300 es\nprecision highp float; precision highp ${kind}; uniform ${kind} s; out vec4 o;
      void main() { o = vec4(texelFetch(s, ${fetch}, 0).r, texture(s, ${sampled}).r, 0.0, 1.0); }`);
    if (p.error) return { error: p.error };
    gl.uniform1i(gl.getUniformLocation(p, 's'), 0);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    return { px: px(0, 0).slice(0, 2), error: err() };
  };
  { // the last texel of a 2D row, of a 3D texture and of the last array layer, fetched and sampled
    const W = out.limits.MAX_TEXTURE_SIZE;
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.R8, W, 1);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, W - 2, 0, 2, 1, gl.RED, gl.UNSIGNED_BYTE, new Uint8Array([100, 200]));
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    out.texture2d = { storage: err(), ...sample('sampler2D', `ivec2(${W - 1}, 0)`, `vec2(${(W - 0.5) / W}, 0.5)`) };
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.R8, W + 1, 1);
    out.texture2d.above = err();
    const D = out.limits.MAX_3D_TEXTURE_SIZE;
    gl.bindTexture(gl.TEXTURE_3D, gl.createTexture());
    gl.texStorage3D(gl.TEXTURE_3D, 1, gl.R8, D, 1, 1);
    gl.texSubImage3D(gl.TEXTURE_3D, 0, D - 1, 0, 0, 1, 1, 1, gl.RED, gl.UNSIGNED_BYTE, new Uint8Array([150]));
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    out.texture3d = { storage: err(), ...sample('sampler3D', `ivec3(${D - 1}, 0, 0)`, `vec3(${(D - 0.5) / D}, 0.5, 0.5)`) };
    const L = out.limits.MAX_ARRAY_TEXTURE_LAYERS;
    gl.bindTexture(gl.TEXTURE_2D_ARRAY, gl.createTexture());
    gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.R8, 1, 1, L);
    gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, 0, L - 1, 1, 1, 1, gl.RED, gl.UNSIGNED_BYTE, new Uint8Array([60]));
    gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    out.layers = { storage: err(), ...sample('sampler2DArray', `ivec3(0, 0, ${L - 1})`, `vec3(0.5, 0.5, ${L - 1}.0)`) };
  }
  { // as many uniform blocks per stage as reported, each read
    const N = Math.min(out.limits.MAX_VERTEX_UNIFORM_BLOCKS, out.limits.MAX_FRAGMENT_UNIFORM_BLOCKS);
    const blocks = (pre) => Array.from({ length: N }, (_, i) => `layout(std140) uniform ${pre}${i} { float ${pre}v${i}; };`).join('\n');
    const sum = (pre) => Array.from({ length: N }, (_, i) => `${pre}v${i}`).join(' + ');
    target(1, 1); gl.viewport(0, 0, 1, 1);
    const p = prog(`#version 300 es\nprecision highp float;\n${blocks('V')}\nout float s; void main() { s = ${sum('V')};
        vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); gl_Position = vec4(p, 0.0, 1.0); }`,
      `#version 300 es\nprecision highp float;\n${blocks('F')}\nin float s; out vec4 o; void main() { o = vec4(s / 255.0, (${sum('F')}) / 255.0, 0.0, 1.0); }`);
    if (p.error) out.uniform_blocks = { error: p.error };
    else {
      for (const [pre, base] of [['V', 0], ['F', N]]) for (let i = 0; i < N; i++) {
        gl.bindBuffer(gl.UNIFORM_BUFFER, gl.createBuffer());
        gl.bufferData(gl.UNIFORM_BUFFER, new Float32Array([i + 1, 0, 0, 0]), gl.STATIC_DRAW);
        gl.uniformBlockBinding(p, gl.getUniformBlockIndex(p, `${pre}${i}`), base + i);
        gl.bindBufferBase(gl.UNIFORM_BUFFER, base + i, gl.getParameter(gl.UNIFORM_BUFFER_BINDING));
      }
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      out.uniform_blocks = { blocks: N, px: px(0, 0).slice(0, 2), error: err() };
    }
  }
  { // indices above 2^30 - 1, no vertex arrays: gl_VertexID places the triangle
    target(1, 1); gl.viewport(0, 0, 1, 1);
    const base = 1073741824;
    prog(`#version 300 es\nvoid main() { int i = gl_VertexID - ${base}; vec2 p = vec2(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0); gl_Position = vec4(p, 0.0, 1.0); }`,
         '#version 300 es\nprecision highp float; out vec4 o; void main() { o = vec4(0.0, 0.0, 1.0, 1.0); }');
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array([base, base + 1, base + 2]), gl.STATIC_DRAW);
    err();
    gl.drawElements(gl.TRIANGLES, 3, gl.UNSIGNED_INT, 0);
    out.element_index = { error: err(), px: px(0, 0) };
  }
  { // Both WebGL versions, the shader constant, and a separate pixel from every WebGL2 output.
    const gl1 = document.createElement('canvas').getContext('webgl');
    const db = gl1.getExtension('WEBGL_draw_buffers');
    const pls = gl.getExtension('WEBGL_shader_pixel_local_storage');
    out.webgl1 = db && [gl1.getParameter(db.MAX_DRAW_BUFFERS_WEBGL), gl1.getParameter(db.MAX_COLOR_ATTACHMENTS_WEBGL)];
    out.webgl2 = [gl.getParameter(gl.MAX_DRAW_BUFFERS), gl.getParameter(gl.MAX_COLOR_ATTACHMENTS)];
    out.planes = pls && [gl.getParameter(pls.MAX_PIXEL_LOCAL_STORAGE_PLANES_WEBGL),
                         gl.getParameter(pls.MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL)];
    gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
    const attach = (slot, format) => {
      gl.bindRenderbuffer(gl.RENDERBUFFER, gl.createRenderbuffer());
      gl.renderbufferStorage(gl.RENDERBUFFER, format, 1, 1);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, slot, gl.RENDERBUFFER, gl.getParameter(gl.RENDERBUFFER_BINDING));
    };
    const slots = Array.from({length: 8}, (_, i) => gl.COLOR_ATTACHMENT0 + i);
    for (const slot of slots) attach(slot, gl.RGBA8);
    attach(gl.DEPTH_STENCIL_ATTACHMENT, gl.DEPTH24_STENCIL8);
    gl.drawBuffers(slots);
    out.complete = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
    gl.viewport(0, 0, 1, 1);
    gl.disable(gl.DITHER);
    gl.enable(gl.DEPTH_TEST);
    gl.clear(gl.DEPTH_BUFFER_BIT | gl.STENCIL_BUFFER_BIT);
    const writes = slots.map((_, i) => `o[${i}] = vec4(${i + 1}.0, float(gl_MaxDrawBuffers), 0.0, 255.0) / 255.0;`);
    const p = prog(FULL, `#version 300 es
      precision highp float;
      layout(location=0) out vec4 o[8];
      void main() { ${writes.join('\n')} }`);
    if (p.error) out.shaderError = p.error;
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    out.pixels = slots.map(slot => { gl.readBuffer(slot); return px(0, 0); });
    out.drawError = err();
  }
  return out;
}"""

# The capture page's webgl.computed_precision (capture/src/core/collect/gpu.ts), getShaderPrecisionFormat, a few
# operations whose binary16 result is known exactly (read from an RGBA32F target), and the capture page's
# render.canvas_geometry recipe hashed (FNV-1a of its pixels).
PRECISION = r"""() => {
  const bitsOf = (gl, stage, p) => {
    const test = `${p} float k, ${p} float one, ${p} float other) { ${p} float s = one + exp2(-k); return s - other > 0.0 ? 1.0 : 0.0; }`;
    const vs = stage === 'VERTEX_SHADER'
      ? `attribute float k; uniform ${p} float one; uniform ${p} float other; varying highp float v; highp float t(${test}
         void main() { v = t(k, one, other); gl_PointSize = 1.0; gl_Position = vec4((k - 0.5) / 16.0 - 1.0, 0.0, 0.0, 1.0); }`
      : `attribute float k; void main() { gl_PointSize = 1.0; gl_Position = vec4((k - 0.5) / 16.0 - 1.0, 0.0, 0.0, 1.0); }`;
    const fs = stage === 'VERTEX_SHADER'
      ? 'precision highp float; varying highp float v; void main() { gl_FragColor = vec4(v, 0.0, 0.0, 1.0); }'
      : `precision highp float; uniform ${p} float one; uniform ${p} float other; highp float t(${test}
         void main() { gl_FragColor = vec4(t(floor(gl_FragCoord.x) + 1.0, one, other), 0.0, 0.0, 1.0); }`;
    const prog = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); gl.attachShader(prog, s);
    }
    gl.bindAttribLocation(prog, 0, 'k');
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return null;
    gl.useProgram(prog);
    gl.uniform1f(gl.getUniformLocation(prog, 'one'), 1);
    gl.uniform1f(gl.getUniformLocation(prog, 'other'), 1);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(Array.from({ length: 32 }, (_, i) => i + 1)), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 1, gl.FLOAT, false, 0, 0);
    gl.viewport(0, 0, 32, 1);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.POINTS, 0, 32);
    const px = new Uint8Array(128);
    gl.readPixels(0, 0, 32, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let bits = 0;
    while (bits < 32 && px[bits * 4] > 127) bits++;
    return bits;
  };
  const c = document.createElement('canvas'); c.width = 32; c.height = 1;
  const gl = c.getContext('webgl', { antialias: false });
  const computed = {}, reported = {};
  for (const stage of ['VERTEX_SHADER', 'FRAGMENT_SHADER']) {
    for (const [key, p] of [['LOW_FLOAT', 'lowp'], ['MEDIUM_FLOAT', 'mediump'], ['HIGH_FLOAT', 'highp']]) {
      computed[`${stage}.${key}`] = bitsOf(gl, stage, p);
      const f = gl.getShaderPrecisionFormat(gl[stage], gl[key]);
      reported[`${stage}.${key}`] = [f.rangeMin, f.rangeMax, f.precision];
    }
    for (const key of ['LOW_INT', 'MEDIUM_INT']) {
      const f = gl.getShaderPrecisionFormat(gl[stage], gl[key]);
      reported[`${stage}.${key}`] = [f.rangeMin, f.rangeMax, f.precision];
    }
  }
  // exact results: (1 + 2^-10)^2, 2048 + 1, 65504 * 2, 2^-24 * 0.5 and * 1.5, in mediump and highp
  const g2 = document.createElement('canvas').getContext('webgl2');
  g2.getExtension('EXT_color_buffer_float');
  const exact = {};
  for (const p of ['mediump', 'highp']) {
    const prog = g2.createProgram();
    for (const [t, s] of [[g2.VERTEX_SHADER, '#version 300 es\nvoid main() { gl_PointSize = 1.0; gl_Position = vec4(float(gl_VertexID) * 0.5 - 0.75, 0.0, 0.0, 1.0); }'],
        [g2.FRAGMENT_SHADER, `#version 300 es\nprecision highp float; uniform ${p} vec4 a; uniform ${p} vec4 b; layout(location = 0) out vec4 o;
          void main() { ${p} vec4 r = floor(gl_FragCoord.x) < 1.0 ? a * b : a + b; o = r; }`]]) {
      const o = g2.createShader(t); g2.shaderSource(o, s); g2.compileShader(o); g2.attachShader(prog, o);
    }
    g2.linkProgram(prog); g2.useProgram(prog);
    g2.uniform4f(g2.getUniformLocation(prog, 'a'), 1 + 2 ** -10, 65504, 2 ** -24, 2048);
    g2.uniform4f(g2.getUniformLocation(prog, 'b'), 1 + 2 ** -10, 2, 0.5, 1);
    g2.bindRenderbuffer(g2.RENDERBUFFER, g2.createRenderbuffer());
    g2.renderbufferStorage(g2.RENDERBUFFER, g2.RGBA32F, 4, 1);
    g2.bindFramebuffer(g2.FRAMEBUFFER, g2.createFramebuffer());
    g2.framebufferRenderbuffer(g2.FRAMEBUFFER, g2.COLOR_ATTACHMENT0, g2.RENDERBUFFER, g2.getParameter(g2.RENDERBUFFER_BINDING));
    g2.viewport(0, 0, 4, 1);
    g2.drawArrays(g2.POINTS, 0, 2);
    const f = new Float32Array(8);
    g2.readPixels(0, 0, 2, 1, g2.RGBA, g2.FLOAT, f);
    exact[p] = { product: Array.from(f.slice(0, 4)), sum: Array.from(f.slice(4, 8)) };
  }
  // render.canvas_geometry's recipe (collect/render.ts drawGeometry)
  const cv = document.createElement('canvas'); cv.width = 240; cv.height = 120;
  const g = cv.getContext('2d');
  const lin = g.createLinearGradient(0, 0, 240, 120);
  lin.addColorStop(0, '#ff6a00'); lin.addColorStop(1, '#2a6cff');
  g.fillStyle = lin; g.fillRect(0, 0, 240, 120);
  g.globalCompositeOperation = 'multiply';
  for (const [x, color] of [[60, 'rgb(255,0,255)'], [120, 'rgb(0,255,255)'], [180, 'rgb(255,255,0)']]) {
    g.fillStyle = color; g.beginPath(); g.arc(x, 60, 50, 0, Math.PI * 2, true); g.closePath(); g.fill();
  }
  g.globalCompositeOperation = 'source-over';
  const rad = g.createRadialGradient(120, 60, 5, 120, 60, 60);
  rad.addColorStop(0, 'rgba(255,255,255,0.8)'); rad.addColorStop(1, 'rgba(0,0,0,0)');
  g.fillStyle = rad; g.fillRect(0, 0, 240, 120);
  g.strokeStyle = 'rgba(20,40,60,0.7)'; g.lineWidth = 3.5;
  g.beginPath(); g.moveTo(10, 110); g.bezierCurveTo(60, -30, 180, 170, 230, 10); g.stroke();
  g.beginPath(); g.ellipse(120, 60, 100, 30, 0.3, 0.2, 5.9); g.stroke();
  g.globalAlpha = 0.5; g.shadowColor = '#000'; g.shadowBlur = 4; g.fillStyle = '#3c3'; g.fillRect(20, 20, 40, 30);
  let h = 0x811c9dc5;
  for (const v of g.getImageData(0, 0, 240, 120).data) h = Math.imul(h ^ v, 16777619) >>> 0;
  return { computed, reported, exact, canvas: h.toString(16) };
}"""

FP32 = dict.fromkeys(f"{s}.{k}" for s in ("VERTEX_SHADER", "FRAGMENT_SHADER")
                     for k in ("LOW_FLOAT", "MEDIUM_FLOAT", "HIGH_FLOAT"))  # fmt: skip


def bits(low: int) -> dict[str, int]:
    return {k: 23 if k.endswith("HIGH_FLOAT") else low for k in FP32}


async def run(expression: str, *args: str, env: dict[str, str] | None = None) -> dict:
    from playwright.async_api import async_playwright

    chromium_or_skip()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=[*SOFTWARE, *args],
                                           env={**os.environ, **(env or {})})  # fmt: skip
        try:
            page = await browser.new_page()
            await page.route(
                "http://lds.test/**", lambda r: r.fulfill(body="<!doctype html>", content_type="text/html")
            )
            await page.goto("http://lds.test/")
            return await page.evaluate(expression)
        finally:
            await browser.close()


_runs: dict[tuple[str, ...], dict] = {}


async def precision(*args: str) -> dict:
    if args not in _runs:
        _runs[args] = await run(PRECISION, *args)
    return _runs[args]


def really(res: dict, lim: dict) -> None:
    """The reported limits work: drawn, fetched, sampled and linked at the limit, refused one above it."""
    rb = res["renderbuffer"]
    assert rb["complete"] and rb["last"] == rb["first"] == [255, 0, 0, 255] and rb["error"] == 0, rb
    assert rb["outside"] in (None, [0, 0, 0, 255]) and rb["above"] == 0x0501, rb  # INVALID_VALUE above the limit
    assert res["texture2d"] == {"storage": 0, "px": [200, 200], "error": 0, "above": 0x0501}, res["texture2d"]
    assert res["texture3d"] == {"storage": 0, "px": [150, 150], "error": 0}, res["texture3d"]
    assert res["layers"] == {"storage": 0, "px": [60, 60], "error": 0}, res["layers"]
    n = min(lim["MAX_VERTEX_UNIFORM_BLOCKS"], lim["MAX_FRAGMENT_UNIFORM_BLOCKS"])
    assert res["uniform_blocks"] == {"blocks": n, "px": [n * (n + 1) // 2] * 2, "error": 0}, res["uniform_blocks"]
    assert res["element_index"] == {"error": 0, "px": [0, 0, 255, 255]}, res["element_index"]
    assert res["webgl1"] == res["webgl2"] == res["planes"] == [8, 8]
    assert res["complete"] and "shaderError" not in res and res["drawError"] == 0, res
    assert res["pixels"] == [[i, 8, 0, 255] for i in range(1, 9)]


@needs["swiftshader_limits"]
async def test_raised_limits_are_reported_and_really_supported():
    stock = await run(LIMITS, env={"LDS_SWIFTSHADER_LIMITS": "1"})  # inherited: the GPU process unsets it
    ref, raised = gpu.table()["swiftshader"]["webgl2.limits"], gpu.table()["swiftshader_limits"]["webgl2.limits"]
    viewport = "swiftshader_viewport" in _features()  # patch 0023: viewports reported to 65536, drawn to 16384
    if viewport:
        raised = {**raised, **gpu.table()["swiftshader_viewport"]["webgl2.limits"]}
    assert stock["limits"] == {k: ref[k] for k in stock["limits"]}, stock["limits"]
    assert stock["limits"]["MAX_TEXTURE_SIZE"] == 8192 and stock["limits"]["MAX_ELEMENT_INDEX"] == 2**30 - 1
    really(stock, stock["limits"])  # stock SwiftShader at its own limits, the same probe
    res = await run(LIMITS, "--lds-swiftshader=limits")
    assert res["limits"] == {k: raised[k] for k in res["limits"]}, res["limits"]
    assert res["limits"] == {
        "MAX_TEXTURE_SIZE": 32768, "MAX_CUBE_MAP_TEXTURE_SIZE": 32768, "MAX_RENDERBUFFER_SIZE": 32768,
        "MAX_3D_TEXTURE_SIZE": 16384, "MAX_ARRAY_TEXTURE_LAYERS": 4096, "MAX_VERTEX_UNIFORM_BLOCKS": 16,
        "MAX_FRAGMENT_UNIFORM_BLOCKS": 16, "MAX_COMBINED_UNIFORM_BLOCKS": 60, "MAX_UNIFORM_BUFFER_BINDINGS": 72,
        "MAX_ELEMENT_INDEX": 2**32 - 2, "MAX_VIEWPORT_DIMS": [65536, 65536] if viewport else [16384, 16384],
    }  # fmt: skip
    really(res, res["limits"])  # column 32767 of a 32768 renderbuffer is drawn through a viewport at 16384


@needs["swiftshader_limits"]
async def test_device_limits_above_stock_swiftshader_are_shown_by_lowering():
    import base64

    apple = {
        "MAX_TEXTURE_SIZE": 16384,
        "MAX_RENDERBUFFER_SIZE": 16384,
        "MAX_VIEWPORT_DIMS": 16384,
        "MAX_VERTEX_UNIFORM_BLOCKS": 16,
        "MAX_FRAGMENT_UNIFORM_BLOCKS": 16,
        "MAX_COMBINED_UNIFORM_BLOCKS": 32,
        "MAX_UNIFORM_BUFFER_BINDINGS": 32,
        "MAX_ELEMENT_INDEX": 4294967294,
    }  # fmt: skip  MacBook Air M4, iPhone
    caps = "--lds-webgl-caps=" + base64.b64encode(json.dumps({"limits": apple}).encode()).decode()
    res = await run(LIMITS, "--lds-swiftshader=limits", caps)
    want = {
        **apple,
        "MAX_VIEWPORT_DIMS": [16384, 16384],
        "MAX_CUBE_MAP_TEXTURE_SIZE": 32768,
        "MAX_3D_TEXTURE_SIZE": 16384,
        "MAX_ARRAY_TEXTURE_LAYERS": 4096,
    }  # fmt: skip  (not lowered here)
    assert res["limits"] == want, res["limits"]
    really(res, res["limits"])  # a 16384 renderbuffer drawn to its last column, a 16384 texture, 16 blocks
    without = await run(LIMITS, caps)  # stock SwiftShader: patch 0020 cannot raise, 8192 stays
    assert without["limits"]["MAX_TEXTURE_SIZE"] == 8192 and without["limits"]["MAX_VERTEX_UNIFORM_BLOCKS"] == 14


@needs["swiftshader_fp16"]
async def test_fp16_rounds_mediump_and_lowp_results_to_binary16():
    stock = await precision()
    assert stock["computed"] == bits(23)  # SwiftShader reports binary16 but computes fp32
    assert stock["reported"]["FRAGMENT_SHADER.MEDIUM_FLOAT"] == [15, 15, 10]
    inherited = await run(PRECISION, env={"LDS_SWIFTSHADER_FP16": "1"})
    assert inherited["computed"] == bits(23)  # not from the browser's environment
    res = await precision("--lds-swiftshader=fp16")
    assert res["computed"] == bits(10), res["computed"]  # vertex and fragment, lowp and mediump; highp keeps fp32
    assert res["reported"] == stock["reported"]
    # the correctly rounded binary16 results, as a binary16 GPU computes them; highp keeps fp32
    m, h = res["exact"]["mediump"], res["exact"]["highp"]
    assert m["product"] == [1 + 2**-9, float("inf"), 0.0, 2048.0], m  # (1+2^-10)^2, 65504*2, 2^-24*0.5 (tie: 0)
    assert m["sum"] == [2 + 2**-9, 65504.0, 0.5, 2048.0], m  # 65504+2 and 2048+1 round to even
    assert h["product"] == [(1 + 2**-10) ** 2, 131008.0, 2**-25, 2048.0], h
    assert h["sum"] == [2 + 2**-9, 65506.0, 0.5 + 2**-24, 2049.0], h
    assert stock["exact"]["mediump"] == h  # stock: fp32 whatever the precision


@needs["angle_precision_highp"]
async def test_highp_class_computes_and_reports_mediump_as_highp():
    res = await precision("--disable-angle-features=enablePrecisionQualifiers")
    assert res["computed"] == bits(23)
    for stage in ("VERTEX_SHADER", "FRAGMENT_SHADER"):
        for kind in ("LOW_FLOAT", "MEDIUM_FLOAT", "HIGH_FLOAT"):
            assert res["reported"][f"{stage}.{kind}"] == [127, 127, 23], (stage, kind)
        for kind in ("LOW_INT", "MEDIUM_INT"):
            assert res["reported"][f"{stage}.{kind}"] == [31, 30, 0], (stage, kind)


@needs["swiftshader_fp16"]
async def test_the_gpu_2d_canvas_draws_at_binary16_and_the_cpu_canvas_does_not():
    stock, fp16 = await precision(), await precision("--lds-swiftshader=fp16")
    assert fp16["canvas"] != stock["canvas"]  # the 2D canvas is drawn on SwiftShader (Skia's half: mediump)
    cpu = await precision("--disable-accelerated-2d-canvas")
    cpu16 = await precision("--disable-accelerated-2d-canvas", "--lds-swiftshader=fp16")
    assert cpu16["canvas"] == cpu["canvas"] != stock["canvas"]  # Skia's CPU raster has no shaders to round
    assert (await precision("--lds-swiftshader=limits"))["canvas"] == stock["canvas"]  # limits change no pixel


# point size, LOD bias and sample counts on SwiftShader, and what a 1024-pixel point and a shader bias of 20
# really do (the clamps are what is reported)
POINT_LOD = r"""() => {
  const c = document.createElement('canvas'); c.width = c.height = 1100;
  const gl = c.getContext('webgl2', { antialias: false, preserveDrawingBuffer: true });
  const prog = (vs, fs) => { const p = gl.createProgram();
    for (const [t, s] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); gl.attachShader(p, o); }
    gl.linkProgram(p); gl.useProgram(p); return p; };
  const out = { point: Array.from(gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)),
                lod: gl.getParameter(gl.MAX_TEXTURE_LOD_BIAS),
                samples: Array.from(gl.getInternalformatParameter(gl.RENDERBUFFER, gl.RGBA8, gl.SAMPLES)) };
  prog('#version 300 es\nvoid main() { gl_Position = vec4(0.0, 0.0, 0.0, 1.0); gl_PointSize = 1024.0; }',
       '#version 300 es\nprecision highp float; out vec4 o; void main() { o = vec4(1.0); }');
  gl.viewport(0, 0, 1100, 1100); gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.POINTS, 0, 1);
  const row = new Uint8Array(1100 * 4); gl.readPixels(0, 550, 1100, 1, gl.RGBA, gl.UNSIGNED_BYTE, row);
  out.pointWidth = row.filter((v, i) => i % 4 === 0 && v === 255).length;
  // a 16x16 texture of 5 levels, each its own red; magnified 2^-20, so only a bias above 15 reaches level 4 (and 5 clamps)
  const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
  for (let l = 0; l < 5; l++) { const n = 16 >> l; gl.texImage2D(gl.TEXTURE_2D, l, gl.RGBA8, n, n, 0, gl.RGBA,
    gl.UNSIGNED_BYTE, new Uint8Array(n * n * 4).fill(l * 50)); }
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST_MIPMAP_NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  prog('#version 300 es\nin vec2 a; out vec2 uv; void main() { uv = a * 0.000001; gl_Position = vec4(a, 0.0, 1.0); }',
       '#version 300 es\nprecision highp float; in vec2 uv; uniform sampler2D s; out vec4 o; ' +
       'void main() { o = texture(s, uv, 40.0); }');
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0); gl.drawArrays(gl.TRIANGLES, 0, 3);
  const px = new Uint8Array(4); gl.readPixels(5, 5, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); out.biased = px[0];
  return out;
}"""


@needs["swiftshader_limits"]
async def test_point_size_lod_bias_and_one_sample_as_reported():
    """Patch 0023 with swiftshader_point_lod: --lds-swiftshader=limits reports points up to 1024 and a LOD bias up
    to 126 and draws and samples so (a 1024-pixel point, a bias that reaches the last level); stock 1023 and 15.
    Patch 0020 with webgl_caps_samples_one: a device's count 1 (Direct3D 11's) is listed on SwiftShader's Vulkan."""
    import base64

    stock = await run(POINT_LOD)  # the bias clamps to 15: the LOD stays below 0, the magnified level 0
    assert (stock["point"], stock["lod"], stock["pointWidth"], stock["biased"]) == ([1, 1023], 15, 1023, 0), stock
    if "swiftshader_point_lod" in _features():  # clamped to 126: the bias of 40 reaches the last level
        res = await run(POINT_LOD, "--lds-swiftshader=limits")
        assert (res["point"], res["lod"], res["pointWidth"], res["biased"]) == ([1, 1024], 126, 1024, 200), res
    if "webgl_caps_samples_one" in _features():
        caps = {"samples": {"32856": [8, 4, 2, 1]}}  # RGBA8, the Windows bucket's
        arg = "--lds-webgl-caps=" + base64.b64encode(json.dumps(caps).encode()).decode()
        res = await run(POINT_LOD, "--lds-swiftshader=limits", arg)
        assert res["samples"] == [8, 4, 2, 1], res


@pytest.mark.parametrize("value", ["highp", "limits,", ",fp16", "limits,,fp16", "LIMITS"])
def test_malformed_swiftshader_modes_stop_the_browser(value):
    if "swiftshader_limits" not in _features():
        pytest.skip("this build lacks swiftshader_limits")
    chromium_or_skip()
    assert chrome_refuses(NATIVE, f"--lds-swiftshader={value}")
