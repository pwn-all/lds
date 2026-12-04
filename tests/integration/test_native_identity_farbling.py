"""LDS-patched Chromium, patch 0006 (--lds-webgl-identity).

WebGL1/2 in an HTMLCanvasElement, an OffscreenCanvas and an OffscreenCanvas in a worker report the given GPU strings
(WebGPU adapter info too) and nothing else changes: limits, rendered pixels and audio; extensions only lose
WEBGL_debug_shaders when an unmasked renderer is given. Masked ("masked": true, or --lds-webgl-caps allow-lists
without WEBGL_debug_renderer_info): no UNMASKED_* value is obtainable and the context creation error names no GPU.
The noise mode (patch 0007) is tested in test_native_profile_noise.py. Pages come from a local HTTP server that
a.test resolves to through --host-resolver-rules. Launched directly with Playwright (the LDS profile plumbing is not
involved).
"""

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.conftest import NATIVE_CHROME, SESSION_GPU_FLAGS, chrome_refuses, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> list[str]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())["features"]
    except (OSError, ValueError, KeyError):
        return []


pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not {"webgl_identity", "webgl_caps"} <= set(_features()),
        reason="no LDS Chromium build with webgl_identity and webgl_caps",
    ),
]

ENVS = ("canvas", "offscreen", "worker")
TYPES = ("webgl", "webgl2")

PAGE = b"""<!doctype html><title>lds</title><body style="margin:0;background:#fff">
<canvas id="shown2d" width="120" height="40" style="position:absolute;left:0;top:0"></canvas>
<canvas id="shownGL" width="64" height="64" style="position:absolute;left:120px;top:0"></canvas>
IFRAME</body>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body, kind = PAGE.replace(b"IFRAME", b""), "text/html"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


# Shared by the page, the iframe and the worker.
LIB = r"""
function b64(u8) {
  let s = '';
  for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192));
  return btoa(s);
}
const blobURL = blob => new Promise(r => { const f = new FileReader(); f.onload = () => r(f.result); f.readAsDataURL(blob); });
function fingerprint2d() {  // the 2D fingerprint an OffscreenCanvas gives in this realm
  const ctx = new OffscreenCanvas(120, 40).getContext('2d');
  draw2d(ctx);
  return b64(ctx.getImageData(0, 0, 120, 40).data);
}
function draw2d(ctx) {  // a fingerprinting-style drawing: text, opaque and translucent shapes, a gradient
  ctx.textBaseline = 'top'; ctx.font = '14px Arial';
  ctx.fillStyle = '#f60'; ctx.fillRect(62, 1, 50, 20);
  ctx.fillStyle = '#069'; ctx.fillText('LDS farbling, 1.0 <canvas>', 2, 15);
  ctx.fillStyle = 'rgba(102, 204, 0, 0.7)'; ctx.fillText('LDS farbling, 1.0 <canvas>', 4, 17);
  const g = ctx.createLinearGradient(0, 0, 120, 0); g.addColorStop(0, 'red'); g.addColorStop(1, 'blue');
  ctx.fillStyle = g; ctx.fillRect(0, 30, 120, 10);
  ctx.beginPath(); ctx.arc(100, 20, 10, 0, Math.PI * 2); ctx.fillStyle = 'rgba(255, 0, 255, 0.5)'; ctx.fill();
}
async function canvas2d(canvas, offscreen) {
  const ctx = canvas.getContext('2d');
  draw2d(ctx);
  const r = {img: b64(ctx.getImageData(0, 0, 120, 40).data), part: b64(ctx.getImageData(30, 10, 40, 20).data),
             out: b64(ctx.getImageData(-5, 25, 20, 20).data)};  // partly outside the canvas
  if (offscreen) r.blob = await blobURL(await canvas.convertToBlob());
  else { r.png = canvas.toDataURL(); r.blob = await blobURL(await new Promise(res => canvas.toBlob(res))); }
  return r;
}
function drawGL(gl) {  // a colour-interpolated triangle on an opaque background
  const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
  const p = gl.createProgram();
  gl.attachShader(p, sh(gl.VERTEX_SHADER, 'attribute vec2 a; attribute vec3 c; varying vec3 v; ' +
                                          'void main() { v = c; gl_Position = vec4(a, 0.0, 1.0); }'));
  gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'precision mediump float; varying vec3 v; ' +
                                            'void main() { gl_FragColor = vec4(v, 1.0); }'));
  gl.bindAttribLocation(p, 0, 'a'); gl.bindAttribLocation(p, 1, 'c');
  gl.linkProgram(p); gl.useProgram(p);
  for (const [i, data, n] of [[0, [-0.9, -0.9, 0.9, -0.7, 0.1, 0.9], 2], [1, [1, 0.2, 0, 0, 0.8, 0.3, 0.1, 0.4, 1], 3]]) {
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, n, gl.FLOAT, false, 0, 0);
  }
  gl.clearColor(0.1, 0.2, 0.3, 1); gl.clear(gl.COLOR_BUFFER_BIT);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
}
function webgl(make) {
  const out = {};
  for (const t of ['webgl', 'webgl2']) {
    const gl = make(t, 64, 64);
    if (!gl) { out[t] = null; continue; }
    const pre = [gl.getParameter(0x9245), gl.getParameter(0x9246), gl.getError()];  // before getExtension
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    const r = {pre, ext: gl.getSupportedExtensions(), dbg: !!dbg,
               strings: [gl.VENDOR, gl.RENDERER, gl.VERSION, gl.SHADING_LANGUAGE_VERSION].map(p => gl.getParameter(p)),
               unmasked: dbg ? [gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL), gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)] : null,
               limits: ['MAX_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE', 'MAX_VERTEX_ATTRIBS', 'MAX_TEXTURE_IMAGE_UNITS',
                        'MAX_VARYING_VECTORS', 'MAX_VIEWPORT_DIMS', 'ALIASED_LINE_WIDTH_RANGE']
                 .map(n => { const v = gl.getParameter(gl[n]); return typeof v === 'number' ? v : Array.from(v); })};
    drawGL(gl);
    const px = new Uint8Array(64 * 64 * 4);
    gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
    const tight = new Uint8Array(39 * 30 * 4);
    gl.readPixels(10, 20, 39, 30, gl.RGBA, gl.UNSIGNED_BYTE, tight);
    // the same area with padded rows (and, in WebGL2, a row length and skipped rows/pixels); 0x77 marks the gaps
    const [len, skipPx, skipRows] = t === 'webgl2' ? [45, 3, 2] : [39, 0, 0];
    gl.pixelStorei(gl.PACK_ALIGNMENT, 8);
    if (t === 'webgl2') {
      gl.pixelStorei(gl.PACK_ROW_LENGTH, len); gl.pixelStorei(gl.PACK_SKIP_PIXELS, skipPx);
      gl.pixelStorei(gl.PACK_SKIP_ROWS, skipRows);
    }
    const stride = Math.ceil(len * 4 / 8) * 8, packed = new Uint8Array((skipRows + 30) * stride).fill(0x77);
    gl.readPixels(10, 20, 39, 30, gl.RGBA, gl.UNSIGNED_BYTE, packed);
    const unpacked = new Uint8Array(39 * 30 * 4);
    for (let y = 0; y < 30; y++)
      unpacked.set(packed.subarray((skipRows + y) * stride + skipPx * 4, (skipRows + y) * stride + (skipPx + 39) * 4), y * 156);
    const gaps = packed.reduce((n, v) => n + (v === 0x77), 0) - unpacked.reduce((n, v) => n + (v === 0x77), 0);
    Object.assign(r, {px: b64(px), tight: b64(tight), unpacked: b64(unpacked), gaps});
    if (gl.canvas.toDataURL) r.png = gl.canvas.toDataURL();
    out[t] = r;
  }
  return out;
}
async function probeWorkerSide() {
  return {c2d: await canvas2d(new OffscreenCanvas(120, 40), true),
          gl: webgl((t, w, h) => new OffscreenCanvas(w, h).getContext(t))};
}
"""

PROBE = """async () => {
  LIB_SRC
  const c = document.createElement('canvas'); c.width = 120; c.height = 40;
  const r = {c2d: await canvas2d(c, false), off2d: await canvas2d(new OffscreenCanvas(120, 40), true),
             gl: {canvas: webgl((t, w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h;
                                               return c.getContext(t, {preserveDrawingBuffer: true}); }),
                  offscreen: webgl((t, w, h) => new OffscreenCanvas(w, h).getContext(t))}};
  const src = LIB_JSON + `; onmessage = async () => { try { postMessage(await probeWorkerSide()); }
                                                     catch (e) { postMessage({error: String(e)}); } };`;
  const w = await new Promise((resolve, reject) => {
    const w = new Worker(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})));
    w.onmessage = e => resolve(e.data); w.onerror = e => reject(new Error(e.message)); w.postMessage(0);
  });
  if (w.error) throw new Error(w.error);
  r.worker2d = w.c2d; r.gl.worker = w.gl;

  // Web Audio: an OfflineAudioContext fingerprint (oscillator -> compressor) and AnalyserNode data read at a suspend
  const ctx = new OfflineAudioContext(1, 5000, 44100);
  const osc = ctx.createOscillator(); osc.type = 'triangle'; osc.frequency.value = 10000;
  const comp = ctx.createDynamicsCompressor();
  comp.threshold.value = -50; comp.knee.value = 40; comp.ratio.value = 12; comp.attack.value = 0; comp.release.value = 0.25;
  osc.connect(comp); comp.connect(ctx.destination); osc.start(0);
  const buf = await ctx.startRendering();
  const copy = new Float32Array(buf.length); buf.copyFromChannel(copy, 0);
  const ac = new OfflineAudioContext(1, 22050, 44100);
  const o2 = ac.createOscillator(); o2.frequency.value = 1000; const an = ac.createAnalyser(); an.fftSize = 1024;
  o2.connect(an); an.connect(ac.destination); o2.start(0);
  let analyser = null;
  ac.suspend(0.25).then(() => {
    const ff = new Float32Array(an.frequencyBinCount), bf = new Uint8Array(an.frequencyBinCount);
    const ft = new Float32Array(an.fftSize), bt = new Uint8Array(an.fftSize + 8).fill(7);  // longer than fftSize
    an.getFloatFrequencyData(ff); an.getByteFrequencyData(bf); an.getFloatTimeDomainData(ft); an.getByteTimeDomainData(bt);
    analyser = {ff: Array.from(ff), bf: Array.from(bf), ft: Array.from(ft), bt: Array.from(bt)};
    ac.resume();
  });
  await ac.startRendering();
  r.audio = {data: Array.from(buf.getChannelData(0)), copy: Array.from(copy), ...analyser};
  return r;
}""".replace("LIB_SRC", LIB).replace("LIB_JSON", json.dumps(LIB))

# Draws the shown canvases (the page's own, displayed ones) for a compositor screenshot.
SHOW = """() => { LIB_SRC
  draw2d(document.getElementById('shown2d').getContext('2d'));
  drawGL(document.getElementById('shownGL').getContext('webgl'));
  return new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
}""".replace("LIB_SRC", LIB)


def readbacks(res: dict) -> dict[str, str]:
    """Every pixel readback of a probe result by name: getImageData/readPixels (base64) and PNGs (data URLs)."""
    out = {}
    for env in ("c2d", "off2d", "worker2d"):
        out.update({f"{env}.{k}": v for k, v in res[env].items()})
    for env in ENVS:
        for t in TYPES:
            out.update(
                {
                    f"gl.{env}.{t}.{k}": res["gl"][env][t][k]
                    for k in ("px", "tight", "unpacked", "png")
                    if k in res["gl"][env][t]
                }
            )
    return out


def gl_info(res: dict) -> dict:
    """What a WebGL context reports apart from pixels and GPU strings."""
    return {
        (env, t): {k: res["gl"][env][t][k] for k in ("ext", "limits", "dbg", "gaps")} for env in ENVS for t in TYPES
    }


async def launch(pw, *args: str):
    return await pw.chromium.launch(
        executable_path=str(NATIVE),
        headless=True,
        args=["--host-resolver-rules=MAP a.test 127.0.0.1", *SESSION_GPU_FLAGS, *args],
    )


async def probe(browser, host: str, port: int, *, screenshot: bool = False) -> dict:
    page = await browser.new_page()
    try:
        await page.goto(f"http://{host}:{port}/")
        res = await page.evaluate(PROBE)
        if screenshot:
            await page.evaluate(SHOW)
            res["screenshot"] = await page.screenshot(clip={"x": 0, "y": 0, "width": 184, "height": 64})
        return res
    finally:
        await page.close()


async def run(port: int, *args: str, host: str = "a.test", screenshot: bool = False) -> dict:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch(pw, *args)
        try:
            return await probe(browser, host, port, screenshot=screenshot)
        finally:
            await browser.close()


_baseline: dict = {}


async def baseline(port: int) -> dict:
    chromium_or_skip()
    if not _baseline:
        _baseline.update(await run(port, screenshot=True))
    return _baseline


def identity_switch(identity: object) -> str:
    return "--lds-webgl-identity=" + base64.b64encode(json.dumps(identity).encode()).decode()


def without_debug_shaders(info: dict) -> dict:
    return {k: {**v, "ext": [e for e in v["ext"] if e != "WEBGL_debug_shaders"]} for k, v in info.items()}


IDENTITY = {
    "vendor": "Google Inc. (LDS Test)",
    "renderer": "ANGLE (LDS Test, LDS Test GPU ™ Direct3D11, D3D11)",
    "unmasked_vendor": "LDS Test Vendor",
    "unmasked_renderer": "LDS Test Renderer (0x00001234)",
}


async def test_baseline_is_deterministic(port):
    base = await baseline(port)
    again = await run(port, screenshot=True)
    assert readbacks(again) == readbacks(base) and again["audio"] == base["audio"]
    assert again["screenshot"] == base["screenshot"]
    for env in ENVS:
        for t in TYPES:
            r = base["gl"][env][t]
            assert r["dbg"] and r["unmasked"][1] and r["strings"][:2] == ["WebKit", "WebKit WebGL"], (env, t)
            assert r["pre"] == [None, None, 0x500], (env, t)  # UNMASKED_* need getExtension first: INVALID_ENUM
            assert r["unpacked"] == r["tight"] and r["gaps"] > 0, (env, t)


async def test_identity_strings_everywhere_and_nothing_else(port):
    base = await baseline(port)
    res = await run(port, identity_switch(IDENTITY))
    for env in ENVS:
        for t in TYPES:
            r, b = res["gl"][env][t], base["gl"][env][t]
            assert r["strings"] == [IDENTITY["vendor"], IDENTITY["renderer"], *b["strings"][2:]], (env, t)
            assert r["unmasked"] == [IDENTITY["unmasked_vendor"], IDENTITY["unmasked_renderer"]], (env, t)
            assert r["pre"] == b["pre"], (env, t)
            # the translated shader source would name the host's backend, not the reported renderer's
            assert "WEBGL_debug_shaders" in b["ext"] and "WEBGL_debug_shaders" not in r["ext"], (env, t)
    assert gl_info(res) == without_debug_shaders(gl_info(base))
    assert readbacks(res) == readbacks(base) and res["audio"] == base["audio"]  # rendering unchanged


async def test_identity_keys_are_optional(port):
    base = await baseline(port)
    res = await run(port, identity_switch({"unmasked_renderer": "Only This", "vendor": None}))
    for env in ENVS:
        for t in TYPES:
            r, b = res["gl"][env][t], base["gl"][env][t]
            assert r["strings"] == b["strings"] and r["unmasked"] == [b["unmasked"][0], "Only This"], (env, t)
    res = await run(port, identity_switch({"vendor": "V", "renderer": "R", "unmasked_vendor": "UV"}))
    assert gl_info(res) == gl_info(base)  # WEBGL_debug_shaders stays without an unmasked renderer


# A rate check of fingerprinting pages: getParameter(UNMASKED_RENDERER_WEBGL) calls per millisecond, 5 ms long
RATE = """(() => { const gl = document.createElement('canvas').getContext('webgl2');
  const d = gl.getExtension('WEBGL_debug_renderer_info'); const rates = [];
  for (let k = 0; k < 7; k++) { let t0 = performance.now(), n = 0;
    while (performance.now() - t0 < 5) { for (let i = 0; i < 10; i++) gl.getParameter(d.UNMASKED_RENDERER_WEBGL); n += 10; }
    rates.push(n / (performance.now() - t0)); }
  return {rate: rates.sort((a, b) => a - b)[3], renderer: gl.getParameter(d.UNMASKED_RENDERER_WEBGL)}; })()"""


async def unmasked_rate(port: int, *args: str) -> dict:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch(pw, *args)
        try:
            page = await browser.new_page()
            await page.goto(f"http://a.test:{port}/")
            return await page.evaluate(RATE)
        finally:
            await browser.close()


async def test_a_reported_unmasked_string_takes_as_long_as_chromes_own(port):
    """A reported string still waits for the GPU process's answer, as Chrome's own does: a page can take more than
    100 calls per ms for a fake; the patch's first version answered about 5000 per ms here."""
    chromium_or_skip()
    stock = await unmasked_rate(port)
    res = await unmasked_rate(port, identity_switch(IDENTITY))
    assert res["renderer"] == IDENTITY["unmasked_renderer"] != stock["renderer"]
    assert stock["rate"] <= 100 and res["rate"] <= max(100, 3 * stock["rate"]), (stock, res)


async def test_masked_no_unmasked_value_obtainable(port):
    base = await baseline(port)
    ext = {t: [e for e in base["gl"]["canvas"][t]["ext"] if e != "WEBGL_debug_renderer_info"] for t in TYPES}
    caps = (
        "--lds-webgl-caps="
        + base64.b64encode(json.dumps({"ext1": ext["webgl"], "ext2": ext["webgl2"]}).encode()).decode()
    )
    for extra in ((), (identity_switch(IDENTITY),)):
        res = await run(port, caps, *extra)
        for env in ENVS:
            for t in TYPES:
                r = res["gl"][env][t]
                expected = [e for e in ext[t] if not extra or e != "WEBGL_debug_shaders"]
                assert not r["dbg"] and r["unmasked"] is None and r["ext"] == expected, (env, t, extra)
                assert r["pre"] == [None, None, 0x500], (env, t, extra)
                assert r["strings"][:2] == (
                    [IDENTITY["vendor"], IDENTITY["renderer"]] if extra else ["WebKit", "WebKit WebGL"]
                )


async def test_masked_identity_offers_no_debug_renderer_info(port):
    """ "masked": true leaves WEBGL_debug_renderer_info out of every context; nothing else changes, and with an
    unmasked renderer given as well, masked wins (no unmasked value is obtainable at all)."""
    base = await baseline(port)
    for identity in ({"masked": True}, {**IDENTITY, "masked": True}):
        res = await run(port, identity_switch(identity))
        for env in ENVS:
            for t in TYPES:
                r, b = res["gl"][env][t], base["gl"][env][t]
                gone = {"WEBGL_debug_renderer_info"} | (
                    {"WEBGL_debug_shaders"} if "unmasked_renderer" in identity else set()
                )
                assert not r["dbg"] and r["unmasked"] is None and r["pre"] == [None, None, 0x500], (env, t, identity)
                assert r["ext"] == [e for e in b["ext"] if e not in gone], (env, t, identity)
                want = [identity["vendor"], identity["renderer"]] if "vendor" in identity else b["strings"][:2]
                assert r["strings"] == [*want, *b["strings"][2:]], (env, t, identity)
                assert {k: r[k] for k in ("limits", "gaps")} == {k: b[k] for k in ("limits", "gaps")}
        assert readbacks(res) == readbacks(base) and res["audio"] == base["audio"]
    res = await run(port, identity_switch({"masked": False, "unmasked_renderer": "U"}))
    assert all(res["gl"][env][t]["unmasked"][1] == "U" for env in ENVS for t in TYPES)


CREATION_ERROR = """() => ['webgl', 'webgl2'].flatMap(t => [document.createElement('canvas'), new OffscreenCanvas(1, 1)]
  .map(c => { let msg = null; c.addEventListener('webglcontextcreationerror', e => { msg = e.statusMessage; });
              return c.getContext(t) ? null : msg; }))"""


async def test_context_creation_error_names_no_host_gpu(port):
    """A context that cannot be created names the GPU in its webglcontextcreationerror message (here: ANGLE on
    Vulkan without a display); with an identity it names that one, masked it names none."""
    chromium_or_skip()
    from playwright.async_api import async_playwright

    masked = (
        "--lds-webgl-caps="
        + base64.b64encode(json.dumps({"ext1": ["OES_texture_float"], "ext2": []}).encode()).decode()
    )
    async with async_playwright() as pw:
        out = []
        for args in (
            (),
            (identity_switch(IDENTITY),),
            (masked,),
            (masked, identity_switch(IDENTITY)),
            (identity_switch({"masked": True}),),
            (identity_switch({**IDENTITY, "masked": True}),),
        ):
            browser = await launch(pw, "--use-angle=vulkan", *args)
            try:
                page = await browser.new_page()
                await page.goto(f"http://a.test:{port}/")
                out.append(await page.evaluate(CREATION_ERROR))
            finally:
                await browser.close()
    host, *rest = out
    if not all(m and "GL_RENDERER = " in m for m in host):
        pytest.skip(f"no context creation error naming the GPU on this host: {host}")
    no_gpu = "Could not create a WebGL context, VENDOR = 0xffff, DEVICE = 0xffff, "
    for msgs, gl in zip(
        rest,
        [f"GL_VENDOR = {IDENTITY['unmasked_vendor']}, GL_RENDERER = {IDENTITY['unmasked_renderer']}, ", "", "", "", ""],
        strict=True,
    ):
        for m in msgs:
            assert m.startswith(no_gpu + gl + "Sandboxed = ") and m.count("GL_") == (2 if gl else 0), m


@pytest.mark.parametrize(
    "value",
    [
        "--lds-webgl-identity=%%%not-base64",
        "--lds-webgl-identity=" + base64.b64encode(b"{not json").decode(),
        identity_switch(["renderer", "x"]),
        identity_switch({**IDENTITY, "unmasked_vendor": 7}),  # a wrong type ignores every key
        identity_switch({**IDENTITY, "unmasked_vendor": ""}),  # 1..256 characters
        identity_switch({**IDENTITY, "renderer": "x" * 257}),
        identity_switch({**IDENTITY, "renderer": "GPU\nline"}),  # printable only
        identity_switch({**IDENTITY, "webgpu": "nvidia"}),
        identity_switch({**IDENTITY, "webgpu": {"vendor": 1}}),
        identity_switch({**IDENTITY, "masked": "yes"}),  # a boolean
        identity_switch({"masked": 1}),
    ],
)
async def test_malformed_identity_ignored(port, value):
    if "switch_validation" in _features():  # patch 0014: such a switch stops the browser instead
        chromium_or_skip()
        assert chrome_refuses(NATIVE, value)
        return
    base = await baseline(port)
    res = await run(port, value)
    for env in ENVS:
        for t in TYPES:
            r, b = res["gl"][env][t], base["gl"][env][t]
            assert (r["strings"], r["unmasked"]) == (b["strings"], b["unmasked"]), (env, t, value)


WEBGPU = """async () => {
  const info = async () => { const a = await navigator.gpu.requestAdapter();
    return a && [a.info.vendor, a.info.architecture, a.info.device, a.info.description]; };
  const src = `onmessage = async () => { const a = await navigator.gpu.requestAdapter();
    postMessage(a && [a.info.vendor, a.info.architecture, a.info.device, a.info.description]); };`;
  const worker = await new Promise(r => { const w = new Worker(URL.createObjectURL(new Blob([src])));
                                          w.onmessage = e => r(e.data); w.postMessage(0); });
  return {page: await info(), worker};
}"""


async def test_webgpu_adapter_info(port):
    chromium_or_skip()
    from playwright.async_api import async_playwright

    gpu = {"vendor": "lds-vendor", "architecture": "lds-arch", "device": "0x1234", "description": "LDS Test WebGPU"}
    masked_switch = identity_switch({"masked": True, "webgpu": gpu})
    async with async_playwright() as pw:
        out = []
        for args in ((), (identity_switch({"webgpu": gpu}),), (masked_switch,), (masked_switch, "--lds-webgpu-masked")):
            browser = await launch(pw, "--enable-unsafe-webgpu", "--enable-webgpu-developer-features", *args)
            try:
                page = await browser.new_page()
                await page.goto(f"http://localhost:{port}/")  # WebGPU needs a secure context
                out.append(await page.evaluate(WEBGPU))
            finally:
                await browser.close()
    host, res, masked, masked_adapter = out
    if host["page"] is None:
        pytest.skip("no WebGPU adapter on this host")
    assert host["page"] == host["worker"] and host["page"][:2] != ["lds-vendor", "lds-arch"]
    assert res == {"page": list(gpu.values()), "worker": list(gpu.values())}
    empty = {"page": ["", "", "", ""], "worker": ["", "", "", ""]}
    if "webgpu_adapter_masked" in _features():  # patch 0011: masked empties GPUAdapterInfo only with the switch
        assert masked == host  # a stored masked profile (decision b): the host's, given strings ignored
        assert masked_adapter == empty  # no adapter strings at all, given ones included (like Firefox)
    elif "webgpu_masked" in _features():  # 0006: every masked profile, switch or not
        assert masked == masked_adapter == empty
    else:  # an older 0006 reports the given strings
        assert masked == res
