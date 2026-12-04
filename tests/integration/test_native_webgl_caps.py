"""LDS-patched Chromium, patch 0005 (--lds-webgl-caps): WebGL with a weaker device's capabilities.

Checked in an HTMLCanvasElement, an OffscreenCanvas on the main thread and an OffscreenCanvas in a
dedicated worker, for WebGL1 and WebGL2: extensions outside the allow-lists are gone, lowered limits are
reported and enforced, WebGL2 can be switched off, --disable-webgl(2) now reach OffscreenCanvas, a
malformed switch changes nothing (a build with patch 0014 does not start with it) and the GPU strings stay the host's.
Launched directly with Playwright (the LDS profile plumbing is not involved). Runs as a regular user (sandbox).
"""

import base64
import json
import os
from pathlib import Path

import pytest

from tests.conftest import NATIVE_CHROME, chrome_refuses, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> list[str]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())["features"]
    except (OSError, ValueError, KeyError):
        return []


pytestmark = [pytest.mark.chromium,
              pytest.mark.skipif("webgl_caps" not in _features(), reason="no LDS Chromium build with webgl_caps")]

ENVS = ("canvas", "offscreen", "worker")
TYPES = ("webgl", "webgl2")
SUPPORTED = ("MAX_TEXTURE_SIZE", "MAX_CUBE_MAP_TEXTURE_SIZE", "MAX_RENDERBUFFER_SIZE", "MAX_VIEWPORT_DIMS",
             "MAX_3D_TEXTURE_SIZE", "MAX_ARRAY_TEXTURE_LAYERS")

# Runs in a page and in a worker: for each context type, what it reports and whether each reported limit L
# is enforced (the API accepts L, or index L-1, and rejects L+1, or index L).
PROBE = r"""
function probe(make, opts) {
  const LIMITS = ['MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE', 'MAX_VIEWPORT_DIMS',
    'MAX_VERTEX_ATTRIBS', 'MAX_COMBINED_TEXTURE_IMAGE_UNITS', 'MAX_TEXTURE_IMAGE_UNITS',
    'MAX_VERTEX_TEXTURE_IMAGE_UNITS', 'MAX_DRAW_BUFFERS', 'MAX_COLOR_ATTACHMENTS', 'MAX_3D_TEXTURE_SIZE',
    'MAX_ARRAY_TEXTURE_LAYERS'];
  const out = {};
  for (const type of ['webgl', 'webgl2']) {
    const gl = make(type, 1, 1);
    if (!gl) { out[type] = null; continue; }
    const gl2 = type === 'webgl2';
    const r = {ext: gl.getSupportedExtensions(), get: {}, limits: {}, enforced: {}};
    for (const n of opts.names) r.get[n] = gl.getExtension(n) !== null;
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    r.strings = [gl.VENDOR, gl.RENDERER, gl.VERSION, gl.SHADING_LANGUAGE_VERSION].map(p => gl.getParameter(p));
    r.unmasked = dbg ? [gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL), gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)] : null;
    const db = gl2 ? null : gl.getExtension('WEBGL_draw_buffers');
    for (const n of LIMITS) {
      const e = gl2 ? gl[n] : (n === 'MAX_DRAW_BUFFERS' || n === 'MAX_COLOR_ATTACHMENTS') ? (db && db[n + '_WEBGL']) : gl[n];
      if (!e) continue;
      const v = gl.getParameter(e);
      r.limits[n] = typeof v === 'number' ? v : Array.from(v);
    }
    const L = r.limits, E = r.enforced;
    const err = f => { while (gl.getError()) {} f(); return gl.getError(); };
    const bounds = (good, bad, badErr = gl.INVALID_VALUE) => err(good) === gl.NO_ERROR && err(bad) === badErr;
    const bind = target => { const t = gl.createTexture(); gl.bindTexture(target, t); return t; };
    const T = L.MAX_TEXTURE_SIZE, RGBA = gl.RGBA, UB = gl.UNSIGNED_BYTE;

    bind(gl.TEXTURE_2D);
    E.MAX_TEXTURE_SIZE = bounds(() => gl.texImage2D(gl.TEXTURE_2D, 0, RGBA, T, 1, 0, RGBA, UB, null),
                                () => gl.texImage2D(gl.TEXTURE_2D, 0, RGBA, T + 1, 1, 0, RGBA, UB, null))
      && bounds(() => gl.copyTexImage2D(gl.TEXTURE_2D, 0, RGBA, 0, 0, T, 1, 0),
                () => gl.copyTexImage2D(gl.TEXTURE_2D, 0, RGBA, 0, 0, 1, T + 1, 0))
      && (!gl2 || bounds(() => { bind(gl.TEXTURE_2D); gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, T, 1); },
                         () => { bind(gl.TEXTURE_2D); gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, 1, T + 1); }));
    // DOM sources (ImageData, ImageBitmap) and S3TC compressed uploads (2D here, 2D_ARRAY and PBOs below)
    const bitmap = w => { const c = new OffscreenCanvas(w, 1); c.getContext('2d'); return c.transferToImageBitmap(); };
    const s3tc = gl.getExtension('WEBGL_compressed_texture_s3tc'), DXT1 = s3tc && s3tc.COMPRESSED_RGB_S3TC_DXT1_EXT;
    const dxt = (w, h, d = 1) => Math.ceil(w / 4) * Math.ceil(h / 4) * d * 8;  // bytes of a DXT1 image
    for (const src of [w => new ImageData(w, 1), bitmap])
      E.MAX_TEXTURE_SIZE &&= bounds(() => { bind(gl.TEXTURE_2D); gl.texImage2D(gl.TEXTURE_2D, 0, RGBA, RGBA, UB, src(T)); },
                                    () => { bind(gl.TEXTURE_2D); gl.texImage2D(gl.TEXTURE_2D, 0, RGBA, RGBA, UB, src(T + 1)); });
    E.MAX_TEXTURE_SIZE &&= !DXT1 || bounds(
      () => { bind(gl.TEXTURE_2D); gl.compressedTexImage2D(gl.TEXTURE_2D, 0, DXT1, T, 4, 0, new Uint8Array(dxt(T, 4))); },
      () => { bind(gl.TEXTURE_2D); gl.compressedTexImage2D(gl.TEXTURE_2D, 0, DXT1, T + 1, 4, 0, new Uint8Array(dxt(T + 1, 4))); });
    r.s3tc = !!DXT1;

    const C = L.MAX_CUBE_MAP_TEXTURE_SIZE, k = Math.log2(C) - 4, PX = gl.TEXTURE_CUBE_MAP_POSITIVE_X;
    bind(gl.TEXTURE_CUBE_MAP);  // mip level k holds 16x16 at most (a full-size cube face would be too big)
    E.MAX_CUBE_MAP_TEXTURE_SIZE = bounds(() => gl.texImage2D(PX, k, RGBA, 16, 16, 0, RGBA, UB, null),
                                         () => gl.texImage2D(PX, k, RGBA, 17, 17, 0, RGBA, UB, null))
      && err(() => gl.texImage2D(PX, 0, RGBA, C + 1, C + 1, 0, RGBA, UB, null)) === gl.INVALID_VALUE
      && (!gl2 || err(() => { bind(gl.TEXTURE_CUBE_MAP); gl.texStorage2D(gl.TEXTURE_CUBE_MAP, 1, gl.RGBA8, C + 1, C + 1); })
                  === gl.INVALID_VALUE);

    const R = L.MAX_RENDERBUFFER_SIZE;
    gl.bindRenderbuffer(gl.RENDERBUFFER, gl.createRenderbuffer());
    E.MAX_RENDERBUFFER_SIZE = bounds(() => gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA4, R, 1),
                                     () => gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA4, 1, R + 1))
      && (!gl2 || bounds(() => gl.renderbufferStorageMultisample(gl.RENDERBUFFER, 1, gl.RGBA8, R, 1),
                         () => gl.renderbufferStorageMultisample(gl.RENDERBUFFER, 1, gl.RGBA8, R + 1, 1)));

    // MAX_VIEWPORT_DIMS: getParameter(VIEWPORT), the drawing buffer and rendering are all clamped to V.
    const V = L.MAX_VIEWPORT_DIMS[0];
    gl.viewport(0, 0, V + 100, V + 100);
    const vp = Array.from(gl.getParameter(gl.VIEWPORT));
    const big = make(type, V + 16, 1);
    const dbw = big.drawingBufferWidth;
    let rendered = false;
    if (V <= R) {  // a V-wide target: a quad over the left half of a 2V-wide viewport must cover only [0, V/2)
      const fb = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
      const rb = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
      gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA4, V, 1);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb);
      const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
      const p = gl.createProgram();
      gl.attachShader(p, sh(gl.VERTEX_SHADER, 'attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }'));
      gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'void main() { gl_FragColor = vec4(1.0, 0.0, 0.0, 1.0); }'));
      gl.bindAttribLocation(p, 0, 'a');
      gl.linkProgram(p);
      gl.useProgram(p);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 0, -1, -1, 1, 0, 1]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.viewport(0, 0, 2 * V, 1);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      const red = x => { const a = new Uint8Array(4); gl.readPixels(x, 0, 1, 1, RGBA, UB, a); return a[0]; };
      r.pixels = [0, V / 4, V / 2 - 1, V / 2, 3 * V / 4, V - 1].map(x => red(Math.floor(x)));
      rendered = red(Math.floor(V / 4)) === 255 && red(Math.floor(3 * V / 4)) === 0;
      gl.disableVertexAttribArray(0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }
    E.MAX_VIEWPORT_DIMS = vp[2] === V && vp[3] === L.MAX_VIEWPORT_DIMS[1] && dbw === Math.min(V, T, R)
      && (V > R || rendered);

    const A = L.MAX_VERTEX_ATTRIBS;
    E.MAX_VERTEX_ATTRIBS = bounds(() => gl.enableVertexAttribArray(A - 1), () => gl.enableVertexAttribArray(A))
      && bounds(() => gl.vertexAttrib4f(A - 1, 0, 0, 0, 1), () => gl.vertexAttrib4f(A, 0, 0, 0, 1));
    gl.disableVertexAttribArray(A - 1);

    const U = L.MAX_COMBINED_TEXTURE_IMAGE_UNITS;
    E.MAX_COMBINED_TEXTURE_IMAGE_UNITS = bounds(() => gl.activeTexture(gl.TEXTURE0 + U - 1),
                                                () => gl.activeTexture(gl.TEXTURE0 + U), gl.INVALID_ENUM)
      && (!gl2 || bounds(() => gl.bindSampler(U - 1, gl.createSampler()), () => gl.bindSampler(U, gl.createSampler())));
    gl.activeTexture(gl.TEXTURE0);

    if (L.MAX_DRAW_BUFFERS) {
      const drawBuffers = b => gl2 ? gl.drawBuffers(b) : db.drawBuffersWEBGL(b);
      const fb = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
      const D = L.MAX_DRAW_BUFFERS, M = L.MAX_COLOR_ATTACHMENTS;
      E.MAX_DRAW_BUFFERS = bounds(() => drawBuffers(new Array(D).fill(gl.NONE)),
                                  () => drawBuffers(new Array(D + 1).fill(gl.NONE)));
      const rb = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
      gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA4, 1, 1);
      const CA0 = gl2 ? gl.COLOR_ATTACHMENT0 : db.COLOR_ATTACHMENT0_WEBGL;
      E.MAX_COLOR_ATTACHMENTS = bounds(
        () => gl.framebufferRenderbuffer(gl.FRAMEBUFFER, CA0 + M - 1, gl.RENDERBUFFER, rb),
        () => gl.framebufferRenderbuffer(gl.FRAMEBUFFER, CA0 + M, gl.RENDERBUFFER, rb), gl.INVALID_ENUM);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }

    if (gl2) {
      const D3 = L.MAX_3D_TEXTURE_SIZE, N = L.MAX_ARRAY_TEXTURE_LAYERS;
      bind(gl.TEXTURE_3D);
      E.MAX_3D_TEXTURE_SIZE = bounds(() => gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA8, D3, 1, 1, 0, RGBA, UB, null),
                                     () => gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA8, 1, 1, D3 + 1, 0, RGBA, UB, null))
        && err(() => { bind(gl.TEXTURE_3D); gl.texStorage3D(gl.TEXTURE_3D, 1, gl.RGBA8, D3 + 1, 1, 1); }) === gl.INVALID_VALUE;
      bind(gl.TEXTURE_2D_ARRAY);
      E.MAX_ARRAY_TEXTURE_LAYERS = bounds(
        () => gl.texImage3D(gl.TEXTURE_2D_ARRAY, 0, gl.RGBA8, 1, 1, N, 0, RGBA, UB, null),
        () => gl.texImage3D(gl.TEXTURE_2D_ARRAY, 0, gl.RGBA8, 1, 1, N + 1, 0, RGBA, UB, null))
        && err(() => { bind(gl.TEXTURE_2D_ARRAY); gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.RGBA8, 1, 1, N + 1); })
           === gl.INVALID_VALUE;
      const A2 = gl.TEXTURE_2D_ARRAY;
      E.MAX_ARRAY_TEXTURE_LAYERS &&= !DXT1 || bounds(
        () => { bind(A2); gl.compressedTexImage3D(A2, 0, DXT1, 4, 4, N, 0, new Uint8Array(dxt(4, 4, N))); },
        () => { bind(A2); gl.compressedTexImage3D(A2, 0, DXT1, 4, 4, N + 1, 0, new Uint8Array(dxt(4, 4, N + 1))); });
      // the same uploads from a PIXEL_UNPACK_BUFFER
      gl.bindBuffer(gl.PIXEL_UNPACK_BUFFER, gl.createBuffer());
      gl.bufferData(gl.PIXEL_UNPACK_BUFFER, Math.max(4 * (T + 1), dxt(4, 4, N + 1)), gl.STREAM_DRAW);
      E.MAX_TEXTURE_SIZE &&= bounds(() => { bind(gl.TEXTURE_2D); gl.texImage2D(gl.TEXTURE_2D, 0, RGBA, T, 1, 0, RGBA, UB, 0); },
                                    () => { bind(gl.TEXTURE_2D); gl.texImage2D(gl.TEXTURE_2D, 0, RGBA, T + 1, 1, 0, RGBA, UB, 0); })
        && (!DXT1 || bounds(() => { bind(gl.TEXTURE_2D); gl.compressedTexImage2D(gl.TEXTURE_2D, 0, DXT1, T, 4, 0, dxt(T, 4), 0); },
                            () => { bind(gl.TEXTURE_2D); gl.compressedTexImage2D(gl.TEXTURE_2D, 0, DXT1, T + 1, 4, 0, dxt(T + 1, 4), 0); }));
      E.MAX_ARRAY_TEXTURE_LAYERS &&= bounds(
        () => { bind(A2); gl.texImage3D(A2, 0, gl.RGBA8, 1, 1, N, 0, RGBA, UB, 0); },
        () => { bind(A2); gl.texImage3D(A2, 0, gl.RGBA8, 1, 1, N + 1, 0, RGBA, UB, 0); })
        && (!DXT1 || bounds(() => { bind(A2); gl.compressedTexImage3D(A2, 0, DXT1, 4, 4, N, 0, dxt(4, 4, N), 0); },
                            () => { bind(A2); gl.compressedTexImage3D(A2, 0, DXT1, 4, 4, N + 1, 0, dxt(4, 4, N + 1), 0); }));
      gl.bindBuffer(gl.PIXEL_UNPACK_BUFFER, null);
    }
    out[type] = r;
  }
  // Non-WebGL contexts keep the host's limits: a 2D canvas larger than any lowered WebGL limit draws and reads back.
  const c2 = make('2d', 5000, 3000);
  c2.fillStyle = '#f00'; c2.fillRect(0, 0, 5000, 3000); c2.fillStyle = '#00f'; c2.fillRect(4000, 2000, 1000, 1000);
  out.canvas2d = [[0, 0], [3999, 1999], [4999, 2999]].map(([x, y]) => Array.from(c2.getImageData(x, y, 1, 1).data));
  return out;
}
"""

MAIN = """async (opts) => {
  PROBE_SRC
  const canvas = probe((t, w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h;
                                      return c.getContext(t); }, opts);
  const offscreen = probe((t, w, h) => new OffscreenCanvas(w, h).getContext(t), opts);
  const src = PROBE_JSON + `
    onmessage = e => { try { postMessage(probe((t, w, h) => new OffscreenCanvas(w, h).getContext(t), e.data)); }
                       catch (x) { postMessage({error: String(x)}); } };`;
  const worker = await new Promise((resolve, reject) => {
    const w = new Worker(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})));
    w.onmessage = e => resolve(e.data);
    w.onerror = e => reject(new Error(e.message));
    w.postMessage(opts);
  });
  return {canvas, offscreen, worker};
}""".replace("PROBE_SRC", PROBE).replace("PROBE_JSON", json.dumps(PROBE))


def caps_switch(caps: object) -> str:
    return "--lds-webgl-caps=" + base64.b64encode(json.dumps(caps).encode()).decode()


# The host's caps are SwiftShader's on every OS (a GPU's differ per machine: D3D11's MAX_VIEWPORT_DIMS exceeds its
# MAX_RENDERBUFFER_SIZE, its texture units are 16), as on a host without a GPU.
SWIFTSHADER = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-features=SkiaGraphite"]

async def run(*args: str, names: tuple[str, ...] = ()) -> dict:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=[*SWIFTSHADER, *args])
        try:
            page = await browser.new_page()
            await page.route("http://lds.test/**", lambda r: r.fulfill(body="<!doctype html><title>webgl</title>",
                                                                       content_type="text/html"))
            await page.goto("http://lds.test/")
            res = await page.evaluate(MAIN, {"names": list(names)})
        finally:
            await browser.close()
    assert "error" not in res["worker"], res["worker"]
    return res


_baseline: dict = {}


async def baseline() -> dict:
    chromium_or_skip()
    if not _baseline:
        _baseline.update(await run())
    return _baseline


def without_get(res: dict) -> dict:
    return {env: {t: ({k: v for k, v in r.items() if k != "get"} if isinstance(r, dict) else r) for t, r in ctx.items()}
            for env, ctx in res.items()}


CANVAS2D = [[255, 0, 0, 255], [255, 0, 0, 255], [0, 0, 255, 255]]


async def test_baseline_without_switch():
    base = await baseline()
    for env in ENVS:
        for t in TYPES:
            r = base[env][t]
            assert r is not None, (env, t)
            assert r["ext"] == base["canvas"][t]["ext"] and r["limits"] == base["canvas"][t]["limits"], (env, t)
            assert all(r["enforced"].values()), (env, t, r["enforced"])
            assert r["s3tc"], (env, t)  # the compressed upload checks ran
            assert r["pixels"] == base["canvas"][t]["pixels"]
        assert base[env]["canvas2d"] == CANVAS2D, env
    # an empty object (and null keys) changes nothing
    assert without_get(await run(caps_switch({"webgl2": None, "ext1": None, "limits": None}))) == without_get(base)


async def test_extension_allow_lists():
    base = await baseline()
    want = {"webgl": ["ANGLE_instanced_arrays", "OES_texture_float", "WEBGL_draw_buffers", "WEBGL_debug_renderer_info"],
            "webgl2": ["EXT_color_buffer_float", "WEBGL_debug_renderer_info"]}
    blocked = ["EXT_texture_filter_anisotropic", "OES_vertex_array_object", "EXT_disjoint_timer_query_webgl2",
               "ext_texture_filter_anisotropic", "WEBGL_lose_context"]
    for t in TYPES:
        assert set(want[t]) <= set(base["canvas"][t]["ext"])
        assert "EXT_texture_filter_anisotropic" in base["canvas"][t]["ext"]
    res = await run(caps_switch({"ext1": want["webgl"] + ["NOT_AN_EXTENSION"], "ext2": want["webgl2"]}),
                    names=tuple(want["webgl"] + want["webgl2"] + blocked))
    for env in ENVS:
        for t in TYPES:
            r = res[env][t]
            # host order, only the listed ones the host has; OES_texture_float's implicit EXT_float_blend is not listed
            assert r["ext"] == [e for e in base["canvas"][t]["ext"] if e in want[t]], (env, t, r["ext"])
            assert all(r["get"][n] for n in want[t]), (env, t, r["get"])
            assert not any(r["get"][n] for n in blocked), (env, t, r["get"])
            assert r["limits"] == base[env][t]["limits"]


LOWER = {"MAX_TEXTURE_SIZE": 4096, "MAX_CUBE_MAP_TEXTURE_SIZE": 2048, "MAX_RENDERBUFFER_SIZE": 4096,
         "MAX_VIEWPORT_DIMS": 2048, "MAX_3D_TEXTURE_SIZE": 1024, "MAX_ARRAY_TEXTURE_LAYERS": 512}


async def test_limits_lowered_and_enforced():
    base = await baseline()
    host = base["canvas"]["webgl2"]["limits"]
    for name, value in LOWER.items():
        assert value < (host[name][0] if name == "MAX_VIEWPORT_DIMS" else host[name]), (name, host[name])
    res = await run(caps_switch({"limits": LOWER}))
    for env in ENVS:
        for t in TYPES:
            r, b = res[env][t], base[env][t]
            expect = dict(b["limits"])
            for name, value in LOWER.items():
                if name in expect:
                    expect[name] = [value, value] if name == "MAX_VIEWPORT_DIMS" else value
            assert r["limits"] == expect, (env, t, r["limits"])
            assert set(r["enforced"]) >= {n for n in SUPPORTED if n in expect}, (env, t)
            assert all(r["enforced"].values()), (env, t, r["enforced"])
            assert r["ext"] == b["ext"]
            assert r["strings"] == b["strings"] and r["unmasked"] == b["unmasked"]


async def test_non_webgl_contexts_keep_host_limits():
    """The lowest sizes a WebGL context accepts (patch 0020: what Chromium's GPU process requires of any WebGL1
    context; WebGL2 keeps ES 3.0's 2048), while a 2D canvas keeps the host's."""
    base = await baseline()
    low = {"MAX_TEXTURE_SIZE": 2048, "MAX_RENDERBUFFER_SIZE": 512, "MAX_VIEWPORT_DIMS": 512}
    res = await run(caps_switch({"limits": low}))
    for env in ENVS:
        for t in TYPES:
            L, host = res[env][t]["limits"], base[env][t]["limits"]
            want = (2048, 512, [512, 512])
            if t == "webgl2" and "webgl_caps_angle" in _features():  # ES 3.0: renderbuffers and viewports 2048
                want = (2048, host["MAX_RENDERBUFFER_SIZE"], host["MAX_VIEWPORT_DIMS"])
            assert (L["MAX_TEXTURE_SIZE"], L["MAX_RENDERBUFFER_SIZE"], L["MAX_VIEWPORT_DIMS"]) == want, (env, t)
            assert res[env][t]["enforced"]["MAX_TEXTURE_SIZE"] and res[env][t]["enforced"]["MAX_RENDERBUFFER_SIZE"]
        assert res[env]["canvas2d"] == CANVAS2D, env


async def test_limits_never_raised_and_unsupported_ignored():
    base = await baseline()
    host = base["canvas"]["webgl2"]["limits"]
    res = await run(caps_switch({"limits": {
        "MAX_TEXTURE_SIZE": 32, "MAX_CUBE_MAP_TEXTURE_SIZE": 8,      # below the WebGL1 minimum: ignored
        "MAX_RENDERBUFFER_SIZE": host["MAX_RENDERBUFFER_SIZE"] * 4,  # above the host: min(host, value)
        "NOT_A_LIMIT": 1}}))  # fmt: skip
    assert without_get(res) == without_get(base)


async def test_shader_visible_limits_need_patch_0020():
    """Patch 0005 alone leaves the shader-visible limits at the host's (the shader compiler and GLSL constants keep
    them); 0020 (webgl_caps_angle) lowers them in ANGLE, each to a value at or above its context's ES minimum
    (tests/integration/test_native_webgl_device.py checks the shaders)."""
    base = await baseline()
    lowered = {"MAX_VERTEX_ATTRIBS": 12, "MAX_COMBINED_TEXTURE_IMAGE_UNITS": 32, "MAX_TEXTURE_IMAGE_UNITS": 8,
               "MAX_DRAW_BUFFERS": 4, "MAX_COLOR_ATTACHMENTS": 4}  # fmt: skip
    res = await run(caps_switch({"limits": lowered}))
    if "webgl_caps_angle" not in _features():
        assert without_get(res) == without_get(base)
        return
    for env in ENVS:
        for t in TYPES:
            minimum = {"MAX_VERTEX_ATTRIBS": 16, "MAX_TEXTURE_IMAGE_UNITS": 16} if t == "webgl2" else {}
            want = {**base[env][t]["limits"]}
            want |= {k: v for k, v in lowered.items() if k in want and v >= minimum.get(k, 0)}
            assert res[env][t]["limits"] == want, (env, t)
            assert all(res[env][t]["enforced"].values()), (env, t, res[env][t]["enforced"])


async def test_webgl2_false():
    base = await baseline()
    res = await run(caps_switch({"webgl2": False}))
    for env in ENVS:
        assert res[env]["webgl2"] is None, env
        assert res[env]["webgl"]["ext"] == base[env]["webgl"]["ext"]
        assert res[env]["webgl"]["limits"] == base[env]["webgl"]["limits"]


@pytest.mark.parametrize("args, webgl1", [(("--disable-webgl", "--disable-webgl2"), False),
                                          (("--disable-webgl2",), True)])
async def test_disable_switches_reach_offscreen_canvas(args, webgl1):
    await baseline()
    res = await run(*args)
    for env in ENVS:
        assert res[env]["webgl2"] is None, (env, args)
        assert (res[env]["webgl"] is not None) == webgl1, (env, args)


@pytest.mark.parametrize("value", [
    "--lds-webgl-caps=%%%not-base64",
    "--lds-webgl-caps=" + base64.b64encode(b"{not json").decode(),
    caps_switch(["webgl2", False]),
    caps_switch({"webgl2": "no", "ext1": ["OES_texture_float"]}),                     # wrong type: all ignored
    caps_switch({"webgl2": False, "ext2": "EXT_color_buffer_float"}),
    caps_switch({"webgl2": False, "limits": {"MAX_TEXTURE_SIZE": "4096"}}),
    caps_switch({"webgl2": False, "limits": {"MAX_TEXTURE_SIZE": 4096.5}}),
])
async def test_malformed_switch_has_no_effect(value):
    if "switch_validation" in _features():  # patch 0014: such a switch stops the browser instead
        chromium_or_skip()
        assert chrome_refuses(NATIVE, value)
        return
    base = await baseline()
    assert without_get(await run(value)) == without_get(base)


async def test_gpu_strings_not_substituted():
    base = await baseline()
    res = await run(caps_switch({"ext1": ["WEBGL_debug_renderer_info"], "ext2": ["WEBGL_debug_renderer_info"],
                                 "limits": {"MAX_TEXTURE_SIZE": 2048, "MAX_VIEWPORT_DIMS": 2048}}))
    for env in ENVS:
        for t in TYPES:
            assert base[env][t]["unmasked"] and base[env][t]["unmasked"][1], (env, t)
            assert res[env][t]["unmasked"] == base[env][t]["unmasked"], (env, t)
            assert res[env][t]["strings"] == base[env][t]["strings"], (env, t)
