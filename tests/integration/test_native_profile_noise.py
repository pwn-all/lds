"""LDS-patched Chromium, patch 0007: the "profile" noise mode (--lds-farbling-seed).

Every export is compared byte for byte with the reference model (tests/support/lds_noise_model.py): a decoded
toDataURL/toBlob/convertToBlob equals model(getImageData of the same canvas), WebGL default-framebuffer readPixels
equals model(the drawing buffer as drawImage copies it), and an OfflineAudioContext result equals model(the same
render without a seed). getImageData, display, playback and compute paths stay exact. Pages come from a local HTTP
server that a.test and b.test resolve to; both are treated as secure contexts (workers, AudioWorklet).
Launched directly with Playwright, except T13 and T16, which go through LDS.
"""

import asyncio
import base64
import hashlib
import json
import math
import os
import statistics
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest

from lds.runtime.browser import discovery
from lds.runtime.browser.discovery import lds_patch_info
from tests.conftest import NATIVE_CHROME, SESSION_GPU_FLAGS, chrome_refuses, chromium_or_skip, lds_build_json
from tests.support import lds_noise_model as M

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
# A checkout of github.com/KhronosGroup/WebGL (at least sdk/tests/js, sdk/tests/resources and the pages in KHRONOS_PAGES),
# kept outside the repository; T17 runs those pages unmodified and is skipped without it.
KHRONOS = Path(os.environ.get("LDS_KHRONOS_WEBGL", Path.home() / ".cache/lds-tests/khronos-webgl"))


def _features() -> list[str]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())["features"]
    except (OSError, ValueError, KeyError):
        return []


pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif("profile_noise" not in _features(), reason="no LDS Chromium build with profile_noise"),
]

# profile_noise_v3 (patch 0007): unpremultiplied exports also get the translucent rule, float16 PNG exports
# the 16-bit rule and VideoFrame(canvas).copyTo the pixel rule; an older build exports such content exactly.
V3 = "profile_noise_v3" in _features()
# profile_noise_v4 (patch 0095): the keyed pairs; R is the model of this build's rules
V4 = "profile_noise_v4" in _features()
R = M.Build(_features())

SEED_A, SEED_B = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
BAD_SEEDS = ("0123456789ABCDEF0123456789ABCDEF", "0123", "")

PAGE = b"""<!doctype html><title>lds</title><body style="margin:0;background:#fff">
<canvas id="shown2d" width="120" height="40" style="position:absolute;left:0;top:0"></canvas>
<canvas id="shownGL" width="64" height="64" style="position:absolute;left:120px;top:0"></canvas>
IFRAME</body>"""

# Shared by pages, iframes and workers. The fingerprinting-style drawings are written for these tests
# after what common fingerprinting libraries draw (text with an emoji over a #f60 box, multiply-blended circles, a colour-interpolated
# line loop); they are not those libraries' code.
LIB = r"""
const b64 = u8 => { let s = ''; for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192)); return btoa(s); };
const blobURL = async blob => 'data:' + blob.type + ';base64,' + b64(new Uint8Array(await blob.arrayBuffer()));
const canvas = (w, h) => { const c = typeof document === 'undefined' ? new OffscreenCanvas(w, h) : document.createElement('canvas');
                           c.width = w; c.height = h; return c; };
const pixels = (c, x = 0, y = 0, w = c.width, h = c.height) => b64(c.getContext('2d').getImageData(x, y, w, h).data);
const toBlob = c => c.convertToBlob ? c.convertToBlob() : new Promise(r => c.toBlob(r));
function fpText(ctx) {
  ctx.textBaseline = 'alphabetic'; ctx.fillStyle = '#f60'; ctx.fillRect(100, 1, 62, 20);
  ctx.fillStyle = '#069'; ctx.font = '11pt "Times New Roman"';
  const t = 'Cwm fjordbank gly \u{1F603}'; ctx.fillText(t, 2, 15);
  ctx.fillStyle = 'rgba(102, 204, 0, 0.2)'; ctx.font = '18pt Arial'; ctx.fillText(t, 4, 45);
}
function fpGeom(ctx) {
  ctx.globalCompositeOperation = 'multiply';
  for (const [c, x, y] of [['#f2f', 40, 40], ['#2ff', 80, 40], ['#ff2', 60, 80]]) {
    ctx.fillStyle = c; ctx.beginPath(); ctx.arc(x, y, 40, 0, Math.PI * 2, true); ctx.closePath(); ctx.fill();
  }
  ctx.fillStyle = '#f9c'; ctx.arc(60, 60, 60, 0, Math.PI * 2, true); ctx.arc(60, 60, 20, 0, Math.PI * 2, true); ctx.fill('evenodd');
}
function fullBleed(ctx, w, h) {  // opaque everywhere: a gradient with text
  const g = ctx.createLinearGradient(0, 0, w, h); g.addColorStop(0, '#123456'); g.addColorStop(1, '#fedcba');
  ctx.fillStyle = g; ctx.fillRect(0, 0, w, h); ctx.fillStyle = '#c33'; ctx.font = '13px Arial'; ctx.fillText('LDS noise 1.0', 3, h / 2);
}
const IMAGES = {text: [240, 60, fpText], geom: [122, 110, fpGeom], full: [100, 50, (x, w, h) => fullBleed(x, w, h)]};
function program(gl, vs, fs) {
  const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
  const p = gl.createProgram(); gl.attachShader(p, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs));
  gl.bindAttribLocation(p, 0, 'a'); gl.bindAttribLocation(p, 1, 'c'); gl.linkProgram(p); gl.useProgram(p); return p;
}
function attrib(gl, i, data, n) {
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, n, gl.FLOAT, false, 0, 0);
}
const VS = 'attribute vec2 a; attribute vec3 c; varying vec3 v; void main() { v = c; gl_Position = vec4(a, 0.0, 1.0); gl_PointSize = 1.0; }';
const FS = 'precision mediump float; varying vec3 v; void main() { gl_FragColor = vec4(v, 1.0); }';
function drawGL(gl) {  // a colour-interpolated triangle on an opaque background
  program(gl, VS, FS);
  attrib(gl, 0, [-0.9, -0.9, 0.9, -0.7, 0.1, 0.9], 2); attrib(gl, 1, [1, 0.2, 0, 0, 0.8, 0.3, 0.1, 0.4, 1], 3);
  gl.clearColor(0.1, 0.2, 0.3, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES, 0, 3);
}
function loopGL(gl) {  // a colour-interpolated line loop on a transparent background
  program(gl, VS, FS);
  attrib(gl, 0, [-0.8, -0.7, 0.7, -0.8, 0.6, 0.75, -0.2, 0.3, -0.75, 0.8], 2);
  attrib(gl, 1, [1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1, 0, 0, 1, 1], 3);
  gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.LINE_LOOP, 0, 5);
}
function glReads(gl) {  // default-framebuffer reads of a 64x64 WebGL canvas
  const W = gl.drawingBufferWidth, H = gl.drawingBufferHeight, read = (x, y, w, h, fill) => {
    const px = new Uint8Array(w * h * 4).fill(fill || 0); gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, px); return px; };
  const r = {w: W, h: H, px: b64(read(0, 0, W, H)), sub: b64(read(10, 20, 39, 30)), one: b64(read(33, 17, 1, 1)),
             oob: b64(read(-3, -2, W + 6, H + 5, 0x77))};
  const webgl2 = typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext;
  const [len, skipPx, skipRows] = webgl2 ? [45, 3, 2] : [39, 0, 0];
  gl.pixelStorei(gl.PACK_ALIGNMENT, 8);
  if (webgl2) { gl.pixelStorei(gl.PACK_ROW_LENGTH, len); gl.pixelStorei(gl.PACK_SKIP_PIXELS, skipPx); gl.pixelStorei(gl.PACK_SKIP_ROWS, skipRows); }
  const stride = Math.ceil(len * 4 / 8) * 8, packed = new Uint8Array((skipRows + 30) * stride).fill(0x77);
  gl.readPixels(10, 20, 39, 30, gl.RGBA, gl.UNSIGNED_BYTE, packed);
  r.pack = [gl.getParameter(gl.PACK_ALIGNMENT), webgl2 ? gl.getParameter(gl.PACK_ROW_LENGTH) : 0, gl.getError()];
  gl.pixelStorei(gl.PACK_ALIGNMENT, 4);
  if (webgl2) { gl.pixelStorei(gl.PACK_ROW_LENGTH, 0); gl.pixelStorei(gl.PACK_SKIP_PIXELS, 0); gl.pixelStorei(gl.PACK_SKIP_ROWS, 0); }
  const unpacked = new Uint8Array(39 * 30 * 4);
  for (let y = 0; y < 30; y++) unpacked.set(packed.subarray((skipRows + y) * stride + skipPx * 4, (skipRows + y) * stride + (skipPx + 39) * 4), y * 156);
  r.unpacked = b64(unpacked);
  r.gaps = packed.reduce((n, v) => n + (v === 0x77), 0) - unpacked.reduce((n, v) => n + (v === 0x77), 0);
  if (webgl2) {  // a read buffer of NONE (antialiased: Chromium reads the resolved buffer), skip pixels without a row length
    const fail = () => { const p = new Uint8Array(128).fill(0x77); gl.readPixels(2, 3, 4, 4, gl.RGBA, gl.UNSIGNED_BYTE, p); return [b64(p), gl.getError()]; };
    gl.readBuffer(gl.NONE); r.failed = [fail()]; gl.readBuffer(gl.BACK);
    gl.pixelStorei(gl.PACK_SKIP_PIXELS, 1); r.failed.push(fail()); gl.pixelStorei(gl.PACK_SKIP_PIXELS, 0);
  }
  return r;
}
async function imagesGL() {  // a WebGL canvas (OffscreenCanvas in workers): default-framebuffer readPixels and the blob
  const c = canvas(64, 64), gl = c.getContext('webgl', {preserveDrawingBuffer: true}); drawGL(gl);
  const px = new Uint8Array(64 * 64 * 4); gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
  return {px: b64(px), blob: await blobURL(await toBlob(c))};
}
const contextImages = async () => ({c2d: await images2d(), gl: await imagesGL()});
function glRef(c) {  // the drawing buffer as drawImage copies it (exact), top-down
  const r = canvas(c.width, c.height), x = r.getContext('2d'); x.drawImage(c, 0, 0); return pixels(r);
}
async function images2d() {  // the 2D images in this realm: pixels and exports
  const out = {};
  for (const [name, [w, h, draw]] of Object.entries(IMAGES)) {
    const c = canvas(w, h); draw(c.getContext('2d'), w, h);
    out[name] = {w, h, img: pixels(c), blob: await blobURL(await toBlob(c))};
    if (c.toDataURL) { out[name].png = c.toDataURL(); out[name].png2 = c.toDataURL(); }
  }
  return out;
}
async function offlineRender() {  // a fingerprinting-style offline render: a triangle wave through a compressor
  const ctx = new OfflineAudioContext(1, 5000, 44100), osc = ctx.createOscillator(), comp = ctx.createDynamicsCompressor();
  osc.type = 'triangle'; osc.frequency.value = 10000;
  comp.threshold.value = -50; comp.knee.value = 40; comp.ratio.value = 12; comp.attack.value = 0; comp.release.value = 0.25;
  osc.connect(comp); comp.connect(ctx.destination); osc.start(0);
  const buf = await ctx.startRendering(), data = buf.getChannelData(0), copy = new Float32Array(5000);
  buf.copyFromChannel(copy, 0);
  let sum = 0; for (let i = 4500; i < 5000; i++) sum += Math.abs(data[i]);
  return {data: Array.from(data), copy: Array.from(copy), sum};
}
"""

WORKER_SCRIPTS = {
    "/shared.js": LIB + "\nonconnect = async e => e.ports[0].postMessage(await contextImages());",
    "/service.js": LIB + "\nonmessage = async e => e.ports[0].postMessage(await contextImages());",
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body, kind = PAGE.replace(b"IFRAME", b""), "text/html"
        if self.path.startswith("/?frame="):  # a cross-site iframe
            src = f"http://{self.path.split('=', 1)[1]}:{self.server.server_port}/"
            body = PAGE.replace(b"IFRAME", f'<iframe src="{src}"></iframe>'.encode())
        elif self.path in WORKER_SCRIPTS:
            body, kind = WORKER_SCRIPTS[self.path].encode(), "text/javascript"
        elif self.path.startswith("/sdk/"):  # the Khronos conformance pages
            f = (KHRONOS / self.path.split("?", 1)[0].lstrip("/")).resolve()
            if not f.is_relative_to(KHRONOS.resolve()) or not f.is_file():
                self.send_error(404)
                return
            body = f.read_bytes()
            kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}.get(f.suffix, "text/plain")
        self.send_response(200)
        if self.path == "/?isolated":  # crossOriginIsolated, for SharedArrayBuffer
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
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


async def launch(pw, port: int, seed: str | None, *args: str):
    chromium_or_skip()
    origins = ",".join(f"http://{h}:{port}" for h in ("a.test", "b.test"))
    flags = [
        "--host-resolver-rules=MAP a.test 127.0.0.1, MAP b.test 127.0.0.1",
        f"--unsafely-treat-insecure-origin-as-secure={origins}",
        "--autoplay-policy=no-user-gesture-required",
        *SESSION_GPU_FLAGS,
        # 2D canvases on the CPU, as on a host without a GPU: Chrome's toBlob of a GPU canvas unpremultiplies on the GPU
        # and gives translucent pixels 1 off getImageData's and toDataURL's (stock Google Chrome 158 on SwiftShader the
        # same), so "every export = model(getImageData)" holds for a CPU canvas only
        "--disable-accelerated-2d-canvas",
        *args,
        *([f"--lds-farbling-seed={seed}"] if seed is not None else []),
    ]
    for attempt in range(3):  # the install may be swapped while a build is replaced
        try:
            return await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=flags)
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(5)
    raise AssertionError("unreachable")


async def open_page(browser, port: int, host: str = "a.test", frame: str | None = None):
    page = await browser.new_page()
    await page.goto(f"http://{host}:{port}/" + (f"?frame={frame}" if frame else ""))
    return page, (page.frame(url=f"http://{frame}:{port}/") if frame else page.main_frame)


async def evaluate(port: int, js: str, seeds=(None, SEED_A), *args: str, host: str = "a.test", query: str = "") -> list:
    """`js` evaluated on `host` (page `/{query}`) in one launch per seed (None: device mode)."""
    from playwright.async_api import async_playwright

    out = []
    async with async_playwright() as pw:
        for seed in seeds:
            browser = await launch(pw, port, seed, *args)
            try:
                page = await browser.new_page()
                await page.goto(f"http://{host}:{port}/{query}")
                out.append(await page.evaluate(js))
            finally:
                await browser.close()
    return out


def unb64(value: str) -> bytes:
    return base64.b64decode(value)


def decoded(value: str) -> bytes:
    return M.decode_png(value)[2]


def exported(rgba: bytes, w: int, h: int, seed: str, rule: str) -> bytes:
    """What an (unpremultiplied) export of `rgba` contains on this build."""
    return R.noise_pixels(rgba, w, h, seed, rule, translucent=V3)


# ---- the main probe: every readback kind, used by T1, T2, T4, T6, T8, T10 ---------------------------------------------

PROBE = """async () => { LIB
  const r = {c2d: await images2d()};
  const off = {}; for (const [name, [w, h, draw]] of Object.entries(IMAGES)) {
    const c = new OffscreenCanvas(w, h); draw(c.getContext('2d'), w, h);
    off[name] = {img: pixels(c), blob: await blobURL(await c.convertToBlob())};
  }
  r.off2d = off;
  r.gl = {};
  for (const t of ['webgl', 'webgl2']) for (const [scene, draw] of [['tri', drawGL], ['loop', loopGL]]) {
    const c = canvas(64, 64), gl = c.getContext(t, {preserveDrawingBuffer: true}); draw(gl);
    r.gl[t + '.' + scene] = {...glReads(gl), png: c.toDataURL(), blob: await blobURL(await toBlob(c)), ref: glRef(c)};
  }
  r.audio = await offlineRender();
  // AnalyserNode data at a suspend, and the rendered samples it saw (offline: projected input, T10)
  const ac = new OfflineAudioContext(1, 8192, 44100), o2 = ac.createOscillator(), an = ac.createAnalyser();
  o2.type = 'sawtooth'; o2.frequency.value = 1234.5; an.fftSize = 1024; o2.connect(an); an.connect(ac.destination); o2.start(0);
  let analyser = null;
  ac.suspend(4096 / 44100).then(() => {
    const ff = new Float32Array(an.frequencyBinCount), bf = new Uint8Array(an.frequencyBinCount);
    const ft = new Float32Array(an.fftSize), bt = new Uint8Array(an.fftSize);
    an.getFloatFrequencyData(ff); an.getByteFrequencyData(bf); an.getFloatTimeDomainData(ft); an.getByteTimeDomainData(bt);
    analyser = {ff: Array.from(ff), bf: Array.from(bf), ft: Array.from(ft), bt: Array.from(bt)};
    ac.resume();
  });
  const rendered = await ac.startRendering();
  r.analyser = {...analyser, rendered: Array.from(rendered.getChannelData(0).subarray(4096 - 1024, 4096))};
  return r;
}""".replace("LIB", LIB)

SHOW = """() => { LIB
  fpText(document.getElementById('shown2d').getContext('2d'));
  drawGL(document.getElementById('shownGL').getContext('webgl'));
  return new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
}""".replace("LIB", LIB)


async def probe(browser, port: int, host: str = "a.test", frame: str | None = None, screenshot: bool = False) -> dict:
    page, target = await open_page(browser, port, host, frame)
    try:
        res = await target.evaluate(PROBE)
        if screenshot:
            await page.evaluate(SHOW)
            res["screenshot"] = await page.screenshot(clip={"x": 0, "y": 0, "width": 184, "height": 64})
        return res
    finally:
        await page.close()


async def run(port: int, seed: str | None, *, host: str = "a.test", screenshot: bool = False) -> dict:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch(pw, port, seed)
        try:
            return await probe(browser, port, host, screenshot=screenshot)
        finally:
            await browser.close()


_baseline: dict = {}


async def baseline(port: int) -> dict:
    """Device mode: no seed."""
    if not _baseline:
        _baseline.update(await run(port, None, screenshot=True))
    return _baseline


def without_screenshot(res: dict) -> dict:
    return {k: v for k, v in res.items() if k != "screenshot"}


def check_against_model(res: dict, seed: str, base: dict) -> None:
    """P5/P6/P7 on one probe result: every export equals the model of the page's own exact reference."""
    for name, r in res["c2d"].items():
        w, h, img = r["w"], r["h"], unb64(r["img"])
        assert img == unb64(base["c2d"][name]["img"]), name  # getImageData = device
        want = exported(img, w, h, seed, "2d")
        assert decoded(r["png"]) == decoded(r["blob"]) == want, name  # toDataURL = toBlob = model
        assert r["png"] == r["png2"], name  # stable across calls
        off = res["off2d"][name]
        assert decoded(off["blob"]) == exported(unb64(off["img"]), w, h, seed, "2d"), name  # convertToBlob
        check_change(img, want, w, h, "2d", name, seed)
    for name, r in res["gl"].items():
        w, h, b = r["w"], r["h"], base["gl"][name]
        assert r["ref"] == b["ref"], name  # drawImage of the canvas: the drawing buffer itself is the device's
        # readPixels gives the drawing buffer's (premultiplied) bytes and toDataURL unpremultiplied ones, so each is
        # compared with the same call in device mode; they agree on opaque pixels, the only ones that change
        want = exported(decoded(b["png"]), w, h, seed, "webgl")
        assert decoded(r["png"]) == decoded(r["blob"]) == want, name  # WebGL toDataURL/toBlob
        px = unb64(r["px"])
        assert px == R.noise_pixels(unb64(b["px"]), w, h, seed, "webgl"), name
        assert opaque(px) == opaque(M.flip_rows(want, w, h)), name  # readPixels flipped = toDataURL
        check_reads(r, name)
        # a read buffer of NONE and pack parameters the client rejects: exactly as in device mode
        assert r.get("failed") == b.get("failed"), name
        check_change(decoded(b["png"]), want, w, h, "webgl", name, seed)
    assert res["audio"]["data"] == R.noise_audio(base["audio"]["data"], seed)
    assert res["audio"]["copy"] == res["audio"]["data"]


def opaque(rgba: bytes) -> bytes:
    """Non-opaque pixels blanked."""
    return b"".join(rgba[i : i + 4] if rgba[i + 3] == 255 else bytes(4) for i in range(0, len(rgba), 4))


def check_reads(r: dict, name: str) -> None:
    """Sub-rectangle, 1x1, packed and out-of-bounds reads agree with the full read (P5); 0x77 outside stays."""
    w, h, full = r["w"], r["h"], unb64(r["px"])

    def area(x: int, y: int, aw: int, ah: int) -> bytes:
        return b"".join(full[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + aw)] for j in range(ah))

    assert unb64(r["sub"]) == area(10, 20, 39, 30) == unb64(r["unpacked"]), name
    assert unb64(r["one"]) == area(33, 17, 1, 1), name
    assert r["gaps"] > 0 and r["pack"][0] == 8 and r["pack"][2] == 0, (name, r["pack"])
    if "failed" in r:  # skip pixels without a row length: INVALID_OPERATION, the destination untouched
        assert r["failed"][1] == [base64.b64encode(b"\x77" * 128).decode(), 0x0502], (name, r["failed"])
    oob, ow = unb64(r["oob"]), w + 6
    for j in range(h + 5):
        for i in range(ow):
            x, y, px = i - 3, j - 2, oob[4 * (j * ow + i) : 4 * (j * ow + i) + 4]
            assert px == (area(x, y, 1, 1) if 0 <= x < w and 0 <= y < h else b"\x77" * 4), (name, x, y)


def check_change(before: bytes, after: bytes, w: int, h: int, rule: str, name: str, seed: str) -> None:
    """P7: only bit 0 (v4: within the value's keyed pair) of channels in the candidate's set, alpha never, transparent
    pixels never; a translucent pixel (profile_noise_v3) only where the translucent rule's gate passes, and with its
    premultiplied value kept."""
    pairs = R.pairs(seed)
    cands = M.candidates(before, w, h, rule, pairs=pairs)
    tcands = M.translucent_candidates(before, w, h, pairs) if V3 else {}
    for i in range(w * h):
        p, q = before[4 * i : 4 * i + 4], after[4 * i : 4 * i + 4]
        if p == q:
            continue
        if p[3] != 255:
            assert i in tcands and p[3] == q[3] and M.premultiply(p) == M.premultiply(q), (name, i)
            assert all(a == b or R.changes(a, b, seed) for a, b in zip(p, q, strict=True)), (name, i)
            continue
        assert p[3] == q[3] == 255 and i in cands, (name, i)
        changed = [c for c in range(4) if p[c] != q[c]]
        assert all(c < 3 and R.changes(p[c], q[c], seed) and cands[i][0] >> c & 1 for c in changed), (name, i)


# ---- Device mode is the original ---------------------------------------------------------------------------


async def test_t1_baseline_is_deterministic(port):
    base = await baseline(port)
    again = await run(port, None, screenshot=True)
    assert again == base
    for name, r in base["c2d"].items():  # device exports carry getImageData's pixels
        assert decoded(r["png"]) == decoded(r["blob"]) == unb64(r["img"]), name
    for name, r in base["gl"].items():
        assert opaque(unb64(r["px"])) == opaque(M.flip_rows(decoded(r["png"]), r["w"], r["h"])), name
        assert decoded(r["png"]) == unb64(r["ref"]), name
        check_reads(r, name)
    assert base["analyser"]["ft"] == base["analyser"]["rendered"]


@pytest.mark.parametrize("seed", BAD_SEEDS)
async def test_t1_malformed_seed_changes_nothing(port, seed):
    if "switch_validation" in _features():  # patch 0014: such a seed stops the browser instead
        chromium_or_skip()
        assert chrome_refuses(NATIVE, f"--lds-farbling-seed={seed}")
        return
    base = await baseline(port)
    assert await run(port, seed, host="b.test", screenshot=True) == base


async def test_t13_switch_reaches_every_renderer_only_in_profile_mode(port):
    """The seed reaches every renderer process (the page's, a cross-site iframe's); without it none has one."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        for seed in (None, SEED_A):
            browser = await launch(pw, port, seed, "--site-per-process")
            try:
                await open_page(browser, port, "a.test", frame="b.test")
                info = await (await browser.new_browser_cdp_session()).send("SystemInfo.getProcessInfo")
                pids = [p["id"] for p in info["processInfo"] if p["type"] == "renderer"]
                # renderers rewrite their argv into one space-separated title
                cmdlines = [" ".join(psutil.Process(pid).cmdline()).split() for pid in pids]
                assert len(cmdlines) >= 2, cmdlines
                for cmd in cmdlines:
                    seeds = [a for a in cmd if a.startswith("--lds-farbling-seed")]
                    assert seeds == ([f"--lds-farbling-seed={seed}"] if seed else []), cmd
            finally:
                await browser.close()


# ---- Profile mode ---------------------------------------------------------------------------------------------


async def test_t2_static_per_profile_across_sites_reloads_and_launches(port):
    base = await baseline(port)
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch(pw, port, SEED_A)
        try:
            a1 = await probe(browser, port, "a.test", screenshot=True)
            a2 = await probe(browser, port, "a.test")
            b1 = await probe(browser, port, "b.test")
            b_in_a = await probe(browser, port, "a.test", frame="b.test")
        finally:
            await browser.close()
        browser = await launch(pw, port, SEED_A)
        try:
            relaunch = await probe(browser, port, "b.test")
        finally:
            await browser.close()
    check_against_model(a1, SEED_A, base)
    for other in (a2, b1, b_in_a, relaunch):
        assert other == without_screenshot(a1)
    assert a1["screenshot"] == base["screenshot"]  # what is displayed is unchanged
    other_seed = await run(port, SEED_B)
    check_against_model(other_seed, SEED_B, base)
    for name in ("text", "geom", "full"):
        assert other_seed["c2d"][name]["png"] != a1["c2d"][name]["png"] != base["c2d"][name]["png"], name
    assert other_seed["audio"]["sum"] != a1["audio"]["sum"] != base["audio"]["sum"]


CONTEXTS = """async () => { LIB
  const page = await contextImages();
  const dedicated = await new Promise((res, rej) => {
    const w = new Worker(URL.createObjectURL(new Blob([LIB_JSON + '; contextImages().then(postMessage);'])));
    w.onmessage = e => res(e.data); w.onerror = e => rej(new Error(e.message));
  });
  const shared = await new Promise((res, rej) => {
    const w = new SharedWorker('/shared.js'); w.onerror = rej; w.port.onmessage = e => res(e.data); w.port.start(); });
  const reg = await navigator.serviceWorker.register('/service.js');
  const sw = reg.active || await new Promise(r => {
    const w = reg.installing || reg.waiting; w.onstatechange = () => { if (w.state === 'activated') r(w); }; });
  const service = await new Promise(r => { const ch = new MessageChannel(); ch.port1.onmessage = e => r(e.data); sw.postMessage(0, [ch.port2]); });
  // a nested about:blank iframe, as fingerprinting scripts use: same-origin, its own realm
  const f = document.createElement('iframe'); document.body.appendChild(f);
  const g = f.contentWindow.document.createElement('iframe'); f.contentWindow.document.body.appendChild(g);
  const blank = await g.contentWindow.eval('(async () => { ' + LIB_JSON + '\\n; return await contextImages(); })()');
  return {page, dedicated, shared, service, blank};
}""".replace("LIB_JSON", json.dumps(LIB)).replace("LIB", LIB)


async def test_t3_same_values_in_every_context(port):
    dev, res = await evaluate(port, CONTEXTS)
    page = res["page"]
    for name, r in page["c2d"].items():
        want = exported(unb64(r["img"]), r["w"], r["h"], SEED_A, "2d")
        assert decoded(r["png"]) == want, name
        for ctx in ("dedicated", "shared", "service", "blank"):
            other = res[ctx]["c2d"][name]
            assert other["img"] == r["img"] and decoded(other["blob"]) == want, (ctx, name)
    # WebGL: readPixels and toBlob/convertToBlob, in the page and in workers (OffscreenCanvas)
    px = R.noise_pixels(unb64(dev["page"]["gl"]["px"]), 64, 64, SEED_A, "webgl")
    png = exported(decoded(dev["page"]["gl"]["blob"]), 64, 64, SEED_A, "webgl")
    assert png != decoded(dev["page"]["gl"]["blob"])
    for ctx in ("page", "dedicated", "shared", "service", "blank"):
        gl = res[ctx]["gl"]
        assert unb64(gl["px"]) == px and decoded(gl["blob"]) == png, ctx


PLACEHOLDER = """async () => { LIB
async function placeholderDraw(off, kind) {
  if (kind === 'webgl') drawGL(off.getContext('webgl', {preserveDrawingBuffer: true}));
  else fullBleed(off.getContext('2d'), off.width, off.height);
  await new Promise(r => setTimeout(r, 100));
  return {blob: await blobURL(await off.convertToBlob())};
}
  const out = {};
  for (const where of ['page', 'worker']) for (const kind of ['webgl', '2d']) {
    const c = document.createElement('canvas'); c.width = 64; c.height = 64; document.body.appendChild(c);
    const off = c.transferControlToOffscreen();
    let own;
    if (where === 'page') own = await placeholderDraw(off, kind);
    else {
      const src = LIB_SRC + placeholderDraw + 'onmessage = async e => postMessage(await placeholderDraw(e.data.off, e.data.kind));';
      const w = new Worker(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})));
      own = await new Promise(r => { w.onmessage = e => r(e.data); w.postMessage({off, kind}, [off]); });
    }
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    await new Promise(r => setTimeout(r, 300));  // the frame reaches the placeholder
    out[where + '.' + kind] = {...own, png: c.toDataURL(), toBlob: await blobURL(await new Promise(r => c.toBlob(r)))};
  }
  return out;
}""".replace("LIB_SRC", json.dumps(LIB)).replace("LIB", LIB)


async def test_t4_placeholder_exports_like_its_offscreen_canvas(port):
    """P5 for transferControlToOffscreen(): the placeholder's toDataURL/toBlob use the rule of the OffscreenCanvas's
    context (WebGL or 2D), on the main thread and in a worker, so they equal the OffscreenCanvas's convertToBlob."""
    dev, res = await evaluate(port, PLACEHOLDER)
    for case, r in res.items():
        device = decoded(dev[case]["png"])
        assert decoded(dev[case]["blob"]) == device and decoded(dev[case]["toBlob"]) == device, case
        want = exported(device, 64, 64, SEED_A, "webgl" if case.endswith("webgl") else "2d")
        assert want != device, case
        assert decoded(r["blob"]) == want and decoded(r["png"]) == want and decoded(r["toBlob"]) == want, case


SHARED = """async () => { LIB
function gradientGL(gl) {  // a full-canvas colour gradient: many WebGL candidates
  program(gl, VS, FS); attrib(gl, 0, [-1, -1, 1, -1, -1, 1, 1, 1], 2); attrib(gl, 1, [1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1, 1], 3);
  gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
}
  if (!crossOriginIsolated) return null;
  const out = {}, W = 256, H = 256;
  for (const t of ['webgl', 'webgl2']) {
    const c = canvas(W, H), gl = c.getContext(t, {preserveDrawingBuffer: true, antialias: false}); drawGL(gl);
    const packs = t === 'webgl2' ? [[4, 0, 0, 0], [8, 45, 3, 2]] : [[4, 0, 0, 0], [8, 0, 0, 0]];
    for (const [name, [x, y, w, h]] of [['whole', [0, 0, W, H]], ['sub', [10, 20, 39, 30]], ['oob', [-3, -2, W + 6, H + 5]]])
      for (const [align, len, skipPx, skipRows] of packs) {
        if (len && len < w) continue;
        gl.pixelStorei(gl.PACK_ALIGNMENT, align);
        if (t === 'webgl2') { gl.pixelStorei(gl.PACK_ROW_LENGTH, len); gl.pixelStorei(gl.PACK_SKIP_PIXELS, skipPx); gl.pixelStorei(gl.PACK_SKIP_ROWS, skipRows); }
        const size = Math.ceil((len || w) * 4 / align) * align * (h + skipRows) + 64;
        const plain = new Uint8Array(size).fill(0x77), shared = new Uint8Array(new SharedArrayBuffer(size)).fill(0x77);
        gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, plain); gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, shared);
        out[[t, name, align, len].join('.')] = [b64(plain), b64(shared.slice()), gl.getError()];
      }
    gl.pixelStorei(gl.PACK_ALIGNMENT, 4);
    if (t === 'webgl2') { gl.pixelStorei(gl.PACK_ROW_LENGTH, 0); gl.pixelStorei(gl.PACK_SKIP_PIXELS, 0); gl.pixelStorei(gl.PACK_SKIP_ROWS, 0); }
  }
  // A worker scans the array while the page reads into it again and again: it may only ever see the final values.
  const c = canvas(512, 512), gl = c.getContext('webgl', {preserveDrawingBuffer: true, antialias: false}); gradientGL(gl);
  const scan = `onmessage = e => { const {sab, ref, ctl} = e.data, v = new Uint8Array(sab); let seen = 0, scans = 0;
    Atomics.store(ctl, 1, 1);
    while (Atomics.load(ctl, 0) === 0) { for (let i = 0; i < ref.length; i++) if (v[i] !== ref[i]) seen++; scans++; }
    postMessage({seen, scans}); };`;
  out.race = {};
  for (const [name, [x, y, w, h]] of [['whole', [0, 0, 512, 512]], ['sub', [1, 1, 510, 510]]]) {
    const sab = new SharedArrayBuffer(w * h * 4), view = new Uint8Array(sab);
    gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, view);
    const ref = view.slice(), ctl = new Int32Array(new SharedArrayBuffer(8));
    const worker = new Worker(URL.createObjectURL(new Blob([scan], {type: 'text/javascript'})));
    const done = new Promise(r => worker.onmessage = e => r(e.data));
    worker.postMessage({sab, ref, ctl});
    while (Atomics.load(ctl, 1) === 0) await new Promise(r => setTimeout(r, 1));
    for (let i = 0; i < 300; i++) gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, view);
    Atomics.store(ctl, 0, 1);
    out.race[name] = {...await done, final: view.every((v, i) => v === ref[i])};
    worker.terminate();
  }
  return out;
}""".replace("LIB", LIB)


async def test_t4_shared_array_buffer_reads_never_show_device_values(port):
    """readPixels into a SharedArrayBuffer view returns what an ArrayBuffer read returns (whole, part, outside the
    buffer, WebGL2 pack state), and a worker reading the array during the call never sees a value other than the
    final one: the rule is applied before anything is written to a shared destination."""
    for res in await evaluate(port, SHARED, query="?isolated"):
        assert res is not None, "page not crossOriginIsolated"
        race = res.pop("race")
        for name, (plain, shared, error) in res.items():
            assert error == 0 and shared == plain, name
        for name, r in race.items():
            assert r["scans"] > 0 and r["seen"] == 0 and r["final"], (name, r)


LARGE = """async () => { LIB
  // 1100x1100 noisy pixels: a read of part of it is more than the 4 MiB the context keeps, so it goes in 2 strips
  const W = 1100, H = 1100, gl = canvas(W, H).getContext('webgl2', {preserveDrawingBuffer: true, antialias: false});
  program(gl, VS, 'precision highp float; void main() { vec2 p = gl_FragCoord.xy; gl_FragColor = vec4(fract(sin(dot(p, ' +
    'vec2(12.9898, 78.233))) * 43758.5453), fract(p.x * 0.37), fract(p.y * 0.53), 1.0); }');
  attrib(gl, 0, [-1, -1, 1, -1, -1, 1, 1, 1], 2); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  const whole = new Uint8Array(W * H * 4); gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, whole);
  const out = {whole: b64(new Uint8Array(await crypto.subtle.digest('SHA-256', whole))), bad: {}};
  for (const [x, y, w, h] of [[1, 1, W - 2, H - 2], [0, 0, W - 1, H], [0, 0, W, H], [5, 948, 300, 7], [-2, -3, W + 4, H + 6]])
    for (const shared of [false, true]) {
      const n = w * h * 4, view = new Uint8Array(shared ? new SharedArrayBuffer(n) : new ArrayBuffer(n)).fill(0x77);
      gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, view);
      let bad = gl.getError();
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) for (let k = 0; k < 4; k++) {
        const gx = x + i, gy = y + j, inside = gx >= 0 && gy >= 0 && gx < W && gy < H;
        bad += view[4 * (j * w + i) + k] !== (inside ? whole[4 * (gy * W + gx) + k] : 0x77);
      }
      out.bad[[x, y, w, h, shared]] = bad;
    }
  return out;
}""".replace("LIB", LIB)


async def test_t4_reads_larger_than_the_kept_buffer_equal_the_whole_read(port):
    """A read of part of a drawing buffer larger than the 4 MiB the WebGL context keeps (read in strips), into an
    ArrayBuffer or a SharedArrayBuffer, equals those pixels of a read of the whole; bytes outside it stay."""
    dev, prof = await evaluate(port, LARGE, query="?isolated")
    for res in (dev, prof):
        assert len(res["bad"]) == 10 and not any(res["bad"].values()), res["bad"]
    assert prof["whole"] != dev["whole"]


COPIES = """async () => { LIB
  const [w, h] = [100, 50], src = canvas(w, h); fullBleed(src.getContext('2d'), w, h);
  const out = {src: pixels(src), png: src.toDataURL()};
  for (const [name, back] of [['transparent', null], ['translucent', 'rgba(40, 90, 200, 0.5)'], ['opaque', '#888']]) {
    const c = canvas(w + 40, h + 30), x = c.getContext('2d');
    if (back) { x.fillStyle = back; x.fillRect(0, 0, c.width, c.height); }
    x.drawImage(src, 17, 13);
    out[name] = {copy: pixels(c, 17, 13, w, h), png: c.toDataURL()};
  }
  const m = canvas(w, h), mx = m.getContext('2d'); mx.translate(w, 0); mx.scale(-1, 1); mx.drawImage(src, 0, 0);
  out.mirror = {copy: pixels(m), png: m.toDataURL()};
  return out;
}""".replace("LIB", LIB)


def crop(rgba: bytes, w: int, x: int, y: int, cw: int, ch: int) -> bytes:
    return b"".join(rgba[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + cw)] for j in range(ch))


def mirror(rgba: bytes, w: int, h: int) -> bytes:
    return b"".join(rgba[4 * (y * w + x) : 4 * (y * w + x) + 4] for y in range(h) for x in reversed(range(w)))


async def test_t4_copies_and_mirrors_export_like_the_source(port):
    _, res = await evaluate(port, COPIES)
    w, h, src = 100, 50, unb64(res["src"])
    export = decoded(res["png"])
    assert export == exported(src, w, h, SEED_A, "2d") and export != src
    for name in ("transparent", "translucent", "opaque"):
        r = res[name]
        assert unb64(r["copy"]) == src, name  # drawImage at an offset copies exactly (getImageData is exact)
        region = crop(decoded(r["png"]), w + 40, 17, 13, w, h)
        if name == "opaque":  # L5: the border of the copy has other neighbours; its interior agrees
            assert crop(region, w, 1, 1, w - 2, h - 2) == crop(export, w, 1, 1, w - 2, h - 2)
        else:
            assert region == export, name
    assert unb64(res["mirror"]["copy"]) == mirror(src, w, h)
    assert decoded(res["mirror"]["png"]) == mirror(export, w, h)


IDEMPOTENT = """async () => { LIB
  const [w, h, draw] = IMAGES.text, c = canvas(w, h), x = c.getContext('2d', {willReadFrequently: true}); draw(x, w, h);
  const png = c.toDataURL(), img = new Image(); img.src = png; await img.decode();
  const c2 = canvas(w, h); c2.getContext('2d').drawImage(img, 0, 0);
  const out = {png, drawn: pixels(c2), again: c2.toDataURL(), img: pixels(c)};
  const before = pixels(c);
  for (let i = 0; i < 50; i++) x.putImageData(x.getImageData(0, 0, w, h), 0, 0);
  out.cycles = pixels(c) === before;
  // re-rendering the result, and a pass-through AudioWorklet tap of the same graph
  const fp = await offlineRender(), ctx = new OfflineAudioContext(1, 5000, 44100), buf = ctx.createBuffer(1, 5000, 44100);
  buf.copyToChannel(Float32Array.from(fp.data), 0);
  const s = ctx.createBufferSource(); s.buffer = buf; s.connect(ctx.destination); s.start(0);
  out.rerender = Array.from((await ctx.startRendering()).getChannelData(0));
  out.fp = fp.data;
  const wc = new OfflineAudioContext(1, 5000, 44100);
  await wc.audioWorklet.addModule(URL.createObjectURL(new Blob([`registerProcessor('tap', class extends AudioWorkletProcessor {
    constructor() { super(); this.seen = []; }
    process(inputs, outputs) {
      const i = inputs[0][0], o = outputs[0][0];
      if (i) { o.set(i); this.seen.push(...i); }
      if (this.seen.length >= 4992 && !this.sent) { this.sent = true; this.port.postMessage(this.seen); }
      return true;
    } });`], {type: 'text/javascript'})));
  const node = new AudioWorkletNode(wc, 'tap', {outputChannelCount: [1]}), osc = wc.createOscillator(), comp = wc.createDynamicsCompressor();
  osc.type = 'triangle'; osc.frequency.value = 10000;
  comp.threshold.value = -50; comp.knee.value = 40; comp.ratio.value = 12; comp.attack.value = 0; comp.release.value = 0.25;
  osc.connect(comp); comp.connect(node); node.connect(wc.destination); osc.start(0);
  const tap = new Promise(r => { node.port.onmessage = e => r(e.data); });
  out.worklet = Array.from((await wc.startRendering()).getChannelData(0));
  out.tap = await tap;
  return out;
}""".replace("LIB", LIB)


async def test_t5_exports_and_audio_are_idempotent(port):
    for res in await evaluate(port, IDEMPOTENT, (SEED_A,)):
        first = decoded(res["png"])
        # export -> img -> drawImage: opaque pixels are the export's, translucent ones the device's (the translucent
        # rule keeps premultiplied values); exported again, it is the same export
        img = unb64(res["img"])
        drawn = b"".join(first[i : i + 4] if first[i + 3] == 255 else img[i : i + 4] for i in range(0, len(first), 4))
        assert unb64(res["drawn"]) == drawn and decoded(res["again"]) == first
        assert res["cycles"]  # 50 getImageData/putImageData cycles change nothing
        assert res["rerender"] == res["fp"]  # rendering the result again gives the result
        assert res["worklet"] == res["fp"] and res["tap"][:4992] == res["fp"][:4992]  # the tap saw the result


async def test_t6_change_is_bounded(port):
    """P7 is checked by check_against_model; here the share of changed opaque pixels stays small (translucent ones
    keep their premultiplied value: check_change)."""
    base = await baseline(port)
    res = await run(port, SEED_A)
    check_against_model(res, SEED_A, base)
    for name, r in res["c2d"].items():
        img, out = unb64(r["img"]), decoded(r["png"])
        changed = sum(img[i + 3] == 255 and img[i : i + 4] != out[i : i + 4] for i in range(0, len(img), 4))
        opaque = sum(img[i + 3] == 255 for i in range(0, len(img), 4))
        assert changed <= opaque / 32 + 30, (name, changed, opaque)


KNOWN_ANSWERS = """async () => { LIB
  const out = {};
  // a solid fill and a random-pixel read-back check: what was drawn is read back
  const castle = canvas(100, 100), cx = castle.getContext('2d'); cx.fillStyle = 'rgb(0, 127, 255)'; cx.fillRect(0, 0, 100, 100);
  const cd = cx.getImageData(0, 0, 100, 100).data;
  out.castleBad = 0; for (let i = 0; i < cd.length; i += 4) out.castleBad += cd[i] !== 0 || cd[i + 1] !== 127 || cd[i + 2] !== 255 || cd[i + 3] !== 255;
  out.castlePng = castle.toDataURL();
  let flagged = 0; const rnd = (s => () => (s = (s * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff)(7);
  for (let t = 0; t < 50; t++) {
    const c = canvas(8, 8), x = c.getContext('2d', {willReadFrequently: true}), want = [];
    for (let i = 0; i < 64; i++) { const v = [rnd() * 256 | 0, rnd() * 256 | 0, rnd() * 256 | 0]; want.push(v);
      x.fillStyle = `rgb(${v})`; x.fillRect(i % 8, i >> 3, 1, 1); }
    const d = x.getImageData(0, 0, 8, 8).data;
    if (want.some((v, i) => v[0] !== d[4 * i] || v[1] !== d[4 * i + 1] || v[2] !== d[4 * i + 2])) flagged++;
  }
  out.pixelModsFlagged = flagged;
  const two = canvas(2, 2), tx = two.getContext('2d');
  [['#f00', 0, 0], ['#0f0', 1, 0], ['#00f', 0, 1], ['#ff0', 1, 1]].forEach(([c, x, y]) => { tx.fillStyle = c; tx.fillRect(x, y, 1, 1); });
  out.twoByTwo = two.toDataURL();
  const cleared = canvas(8, 8), clx = cleared.getContext('2d'); clx.fillRect(0, 0, 8, 8); clx.clearRect(0, 0, 8, 8);
  out.cleared = [pixels(cleared), cleared.toDataURL()];
  // opaque putImageData -> getImageData, and the WPT put.unchanged body
  const put = canvas(64, 32), px = put.getContext('2d'), data = px.createImageData(64, 32);
  for (let i = 0; i < data.data.length; i++) data.data[i] = i % 4 === 3 ? 255 : rnd() * 256 | 0;
  px.putImageData(data, 0, 0); out.putExact = pixels(put) === b64(data.data);
  const before = px.getImageData(0, 0, 64, 32); px.putImageData(before, 0, 0);
  out.putUnchanged = b64(px.getImageData(0, 0, 64, 32).data) === b64(before.data);
  // MapLibre-style 5x5 probe and a synthetic Terrarium DEM decoded through OffscreenCanvas + getImageData
  const probe = new ImageData(5, 5); for (let i = 0; i < 100; i++) probe.data[i] = i % 4 === 3 ? 255 : (i * 37) & 255;
  const pc = new OffscreenCanvas(5, 5), ppx = pc.getContext('2d', {willReadFrequently: true}); ppx.putImageData(probe, 0, 0);
  out.mapLibreDistorted = b64(ppx.getImageData(0, 0, 5, 5).data) !== b64(probe.data);
  const dem = new ImageData(256, 256);
  for (let y = 0; y < 256; y++) for (let x = 0; x < 256; x++) {
    const e = Math.round((Math.sin(x / 17) * Math.cos(y / 23) * 3000 + x * y / 9) * 256) / 256 + 32768, i = 4 * (y * 256 + x);
    dem.data[i] = e >> 8; dem.data[i + 1] = e & 255; dem.data[i + 2] = Math.round((e % 1) * 256); dem.data[i + 3] = 255; }
  const bmp = await createImageBitmap(dem), oc = new OffscreenCanvas(256, 256), ox = oc.getContext('2d', {willReadFrequently: true});
  ox.drawImage(bmp, 0, 0); const dd = ox.getImageData(0, 0, 256, 256).data;
  out.demExact = b64(dd) === b64(dem.data);
  // a tolerance-0 flood fill over an antialiased shape (getImageData-based)
  const ff = canvas(64, 64), fx = ff.getContext('2d', {willReadFrequently: true});
  fx.fillStyle = '#fff'; fx.fillRect(0, 0, 64, 64); fx.strokeStyle = '#123'; fx.lineWidth = 2.5; fx.beginPath(); fx.arc(32, 32, 20, 0, 7); fx.stroke();
  const fd = fx.getImageData(0, 0, 64, 64).data, seen = new Uint8Array(64 * 64), stack = [32 * 64 + 32]; let filled = 0;
  const same = i => fd[4 * i] === fd[4 * 2080] && fd[4 * i + 1] === fd[4 * 2080 + 1] && fd[4 * i + 2] === fd[4 * 2080 + 2];
  while (stack.length) { const i = stack.pop(); if (seen[i] || !same(i)) continue; seen[i] = 1; filled++;
    const x = i % 64, y = i >> 6; if (x) stack.push(i - 1); if (x < 63) stack.push(i + 1); if (y) stack.push(i - 64); if (y < 63) stack.push(i + 64); }
  out.floodFilled = filled;
  // exports of gray text, a constant channel, the fingerprinting-style text image and a QR-like image
  const gray = canvas(160, 30), gx = gray.getContext('2d'); gx.fillStyle = '#fff'; gx.fillRect(0, 0, 160, 30);
  gx.fillStyle = '#555'; gx.font = '16px Arial'; gx.fillText('gray text 0123', 4, 20); out.gray = gray.toDataURL();
  const cg = canvas(64, 32), cgx = cg.getContext('2d'), cgd = cgx.createImageData(64, 32);
  for (let i = 0; i < 64 * 32; i++) { cgd.data[4 * i] = (i * 7) & 255; cgd.data[4 * i + 1] = 128; cgd.data[4 * i + 2] = (i * 13 >> 3) & 255; cgd.data[4 * i + 3] = 255; }
  cgx.putImageData(cgd, 0, 0); out.constG = cg.toDataURL();
  const [tw, th] = IMAGES.text, text = canvas(tw, th); fpText(text.getContext('2d')); out.text = text.toDataURL();
  const qr = canvas(84, 84), qx = qr.getContext('2d'); qx.fillStyle = '#fff'; qx.fillRect(0, 0, 84, 84); qx.fillStyle = '#000';
  for (let y = 0; y < 21; y++) for (let x = 0; x < 21; x++) if (((x * 7 + y * 13) ^ (x * y)) % 3 === 0) qx.fillRect(4 * x, 4 * y, 4, 4);
  out.qr = [pixels(qr), qr.toDataURL()];
  // flat WebGL primitives: size-1 points on transparent black, a 1-px line on opaque black
  const pts = canvas(32, 32), pg = pts.getContext('webgl', {preserveDrawingBuffer: true, antialias: false}); program(pg, VS, FS);
  attrib(pg, 0, [-0.5, -0.5, 0.1, 0.3, 0.6, -0.2, -0.3, 0.7], 2); attrib(pg, 1, [1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1, 0], 3);
  pg.clearColor(0, 0, 0, 0); pg.clear(pg.COLOR_BUFFER_BIT); pg.drawArrays(pg.POINTS, 0, 4);
  const line = canvas(32, 32), lg = line.getContext('webgl', {preserveDrawingBuffer: true, antialias: false}); program(lg, VS, FS);
  attrib(lg, 0, [-0.9, -0.8, 0.85, 0.7], 2); attrib(lg, 1, [1, 0.5, 0, 1, 0.5, 0], 3);
  lg.clearColor(0, 0, 0, 1); lg.clear(lg.COLOR_BUFFER_BIT); lg.drawArrays(lg.LINES, 0, 2);
  out.flatGL = [pts, line].map(c => { const gl = c.getContext('webgl'), p = new Uint8Array(32 * 32 * 4);
    gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.UNSIGNED_BYTE, p); return [b64(p), c.toDataURL()]; });
  // audio: a constant 0.5, silence, a fresh analyser, a delayed start, and exact channel relations
  const ac = new OfflineAudioContext(1, 256, 44100), cs = ac.createConstantSource(); cs.offset.value = 0.5; cs.connect(ac.destination); cs.start();
  out.half = Array.from((await ac.startRendering()).getChannelData(0));
  const sc = new OfflineAudioContext(1, 256, 44100); out.silence = Array.from((await sc.startRendering()).getChannelData(0));
  const fa = new OfflineAudioContext(1, 256, 44100).createAnalyser(), fb = new Float32Array(fa.frequencyBinCount); fa.getFloatFrequencyData(fb);
  out.freshAnalyser = Array.from(new Set(fb)).map(String);
  const rc = new OfflineAudioContext(3, 4096, 44100), o = rc.createOscillator(), mg = rc.createChannelMerger(3);
  o.type = 'sawtooth'; o.frequency.value = 333.3; const neg = rc.createGain(), dbl = rc.createGain(); neg.gain.value = -1; dbl.gain.value = 2;
  o.connect(mg, 0, 0); o.connect(neg); neg.connect(mg, 0, 1); o.connect(dbl); dbl.connect(mg, 0, 2); mg.connect(rc.destination);
  o.start(100 / 44100);
  const rb = await rc.startRendering(); out.relations = [0, 1, 2].map(i => Array.from(rb.getChannelData(i)));
  return out;
}""".replace("LIB", LIB)


async def test_t7_known_answers_data_and_invariants_stay_exact(port):
    dev, prof = await evaluate(port, KNOWN_ANSWERS)
    for res in (dev, prof):
        assert res["castleBad"] == 0 and res["pixelModsFlagged"] == 0, res
        assert res["putExact"] and res["putUnchanged"] and not res["mapLibreDistorted"] and res["demExact"]
        assert set(res["half"]) == {0.5} and set(res["silence"]) == {0} and res["freshAnalyser"] == ["-Infinity"]
        ch0, ch1, ch2 = res["relations"]
        assert set(ch0[:100]) == {0} and any(ch0[100:])  # nothing before the start
        assert ch1 == [-v for v in ch0] and ch2 == [2 * v for v in ch0]  # negation and x2 stay exact
    for key in ("castlePng", "twoByTwo", "cleared", "qr", "floodFilled"):
        assert prof[key] == dev[key], key
    assert decoded(prof["qr"][1]) == unb64(prof["qr"][0])
    gray = decoded(prof["gray"])
    assert gray != decoded(dev["gray"]) and all(gray[i] == gray[i + 1] == gray[i + 2] for i in range(0, len(gray), 4))
    const_g = decoded(prof["constG"])
    assert const_g != decoded(dev["constG"]) and set(const_g[1::4]) == {128}

    def f60(png: str) -> int:
        d = decoded(png)
        return sum(d[i : i + 4] == b"\xff\x66\x00\xff" for i in range(0, len(d), 4))

    assert prof["text"] != dev["text"] and f60(prof["text"]) == f60(dev["text"]) > 500
    for (p_px, p_png), (d_px, d_png) in zip(prof["flatGL"], dev["flatGL"], strict=True):
        assert p_px == d_px and p_png == d_png  # flat primitives have no candidates
    assert prof["relations"] != dev["relations"]


T8_REALTIME = """async () => {
  const ctx = new AudioContext(); await ctx.resume();
  await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([`registerProcessor('grab', class extends AudioWorkletProcessor {
    process(inputs) { const i = inputs[0][0]; if (i && !this.sent) { this.sent = true; this.port.postMessage(Array.from(i)); } return true; } });`],
    {type: 'text/javascript'})));
  const cs = ctx.createConstantSource(); cs.offset.value = 0.3; const node = new AudioWorkletNode(ctx, 'grab');
  const an = ctx.createAnalyser(); cs.connect(node); cs.connect(an); node.connect(ctx.destination); cs.start();
  const got = await Promise.race([new Promise(r => { node.port.onmessage = e => r(e.data); }), new Promise(r => setTimeout(() => r(null), 5000))]);
  await new Promise(r => setTimeout(r, 200));
  const t = new Float32Array(an.fftSize); an.getFloatTimeDomainData(t);
  await ctx.close();
  return {state: ctx.state, worklet: got, analyser: Array.from(new Set(t)), expected: Math.fround(0.3)};
}"""


async def test_t8_realtime_audio_is_exact(port):
    """Realtime contexts (playback, recording, live analysers) are not changed by default: a constant 0.3 stays
    fround(0.3). With --lds-noise-surfaces audio_realtime (patch 0086) the inputs a page reads there (the
    AudioWorklet's, the AnalyserNode's) get the audio rule, keyed by the seed: no longer the constant, the same at every
    run; what reaches the destination is not read back here (it plays as it is)."""
    for res in await evaluate(port, T8_REALTIME, (SEED_A,)):
        if res["worklet"] is None:
            pytest.skip("no realtime audio rendering in this headless environment")
        assert set(res["worklet"]) == {res["expected"]}, res["worklet"][:4]
        assert set(res["analyser"]) <= {res["expected"], 0}, res["analyser"]
    if "noise_audio_realtime" not in _features():
        return
    noised = [r for r in await evaluate(port, T8_REALTIME, (SEED_A,), "--lds-noise-surfaces=audio,audio_realtime")]
    for res in noised:
        # the rule is keyed by the value (f(f(x)) = f(x)): a constant input becomes one other value
        assert set(res["worklet"]) != {res["expected"]}, res
        assert all(abs(v - res["expected"]) < 1e-4 for v in res["worklet"]), res
        assert set(res["analyser"]) - {0} != {res["expected"]}, res["analyser"][:4]  # the analyser's input too
    again = await evaluate(port, T8_REALTIME, (SEED_A,), "--lds-noise-surfaces=audio,audio_realtime")
    assert sorted(set(again[0]["worklet"])) == sorted(set(noised[0]["worklet"]))  # the profile's, run after run
    assert chrome_refuses(NATIVE, f"--lds-farbling-seed={SEED_A}", "--lds-noise-surfaces=audio_realtime,x")


# ---- Compute and audio rules --------------------------------------------------------------------------------

COMPUTE = """async () => {
  const b64 = u8 => { let s = ''; for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192)); return btoa(s); };
  const out = {}, c = document.createElement('canvas'); c.width = c.height = 32;
  const gl = c.getContext('webgl2', {preserveDrawingBuffer: true});
  // an FBO holding IEEE float bytes in RGBA8 (as tfjs packs them), read back exactly
  const bytes = new Uint8Array(new Float32Array(32 * 32).map((_, i) => Math.sin(i) * 1e3 + i / 7).buffer);
  const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 32, 32, 0, gl.RGBA, gl.UNSIGNED_BYTE, bytes);
  const fb = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
  const fbo = new Uint8Array(32 * 32 * 4); gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.UNSIGNED_BYTE, fbo);
  out.fboExact = b64(fbo) === b64(bytes);
  // RGBA32F and RGBA8UI attachments
  gl.getExtension('EXT_color_buffer_float');
  const ft = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, ft);
  const fdata = new Float32Array(32 * 32 * 4).map((_, i) => Math.cos(i) * 0.5 + 0.5);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, 32, 32, 0, gl.RGBA, gl.FLOAT, fdata);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, ft, 0);
  const fr = new Float32Array(32 * 32 * 4); gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.FLOAT, fr);
  out.floatExact = fr.every((v, i) => v === fdata[i]);
  const it = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, it);
  const idata = new Uint8Array(32 * 32 * 4).map((_, i) => (i * 31) & 255);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8UI, 32, 32, 0, gl.RGBA_INTEGER, gl.UNSIGNED_BYTE, idata);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, it, 0);
  const ir = new Uint32Array(32 * 32 * 4); gl.readPixels(0, 0, 32, 32, gl.RGBA_INTEGER, gl.UNSIGNED_INT, ir);
  out.intExact = ir.every((v, i) => v === idata[i]);
  // the default framebuffer: a colourful scene, read into a PIXEL_PACK_BUFFER (compute path: exact)
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.enable(gl.SCISSOR_TEST);
  for (let i = 0; i < 64; i++) { gl.scissor(i % 8 * 4, (i >> 3) * 4, 4, 4); gl.clearColor((i * 37 % 255) / 255, (i * 91 % 255) / 255, (i * 13 % 255) / 255, 1); gl.clear(gl.COLOR_BUFFER_BIT); }
  for (let i = 0; i < 32; i++) { gl.scissor(i, (i * 7) % 32, 1, 1); gl.clearColor(i / 32, 1 - i / 32, 0.5, 1); gl.clear(gl.COLOR_BUFFER_BIT); }
  gl.disable(gl.SCISSOR_TEST);
  const pbo = gl.createBuffer(); gl.bindBuffer(gl.PIXEL_PACK_BUFFER, pbo); gl.bufferData(gl.PIXEL_PACK_BUFFER, 32 * 32 * 4, gl.STREAM_READ);
  gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.UNSIGNED_BYTE, 0);
  const viaPbo = new Uint8Array(32 * 32 * 4); gl.getBufferSubData(gl.PIXEL_PACK_BUFFER, 0, viaPbo); gl.bindBuffer(gl.PIXEL_PACK_BUFFER, null);
  out.pbo = b64(viaPbo);
  // a read buffer of NONE without antialiasing fails: the destination stays as it is (no noise, no other bytes)
  { const c2 = document.createElement('canvas'); c2.width = c2.height = 8;
    const g2 = c2.getContext('webgl2', {antialias: false}); g2.clearColor(0.3, 0.6, 0.9, 1); g2.clear(g2.COLOR_BUFFER_BIT);
    g2.readBuffer(g2.NONE); const p = new Uint8Array(64).fill(0x77); g2.readPixels(1, 1, 4, 4, g2.RGBA, g2.UNSIGNED_BYTE, p);
    out.none = [p.every(v => v === 0x77), g2.getError()]; }
  // texImage2D(canvas) of a 2D canvas, drawn into an FBO and read back
  const src = document.createElement('canvas'); src.width = src.height = 32; const sx = src.getContext('2d');
  const g = sx.createLinearGradient(0, 0, 32, 32); g.addColorStop(0, '#0af'); g.addColorStop(1, '#fa0'); sx.fillStyle = g; sx.fillRect(0, 0, 32, 32);
  const t2 = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t2); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);
  gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t2, 0);
  const tr = new Uint8Array(32 * 32 * 4); gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.UNSIGNED_BYTE, tr); out.texCanvas = b64(tr);
  // the same canvas through createImageBitmap
  const t3 = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t3);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, await createImageBitmap(src));
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t3, 0);
  const br = new Uint8Array(32 * 32 * 4); gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.UNSIGNED_BYTE, br); out.texBitmap = b64(br);
  out.srcRead = b64(sx.getImageData(0, 0, 32, 32).data);
  // the same drawing on a 2D OffscreenCanvas, its transferToImageBitmap as a texture
  const off = new OffscreenCanvas(32, 32), ox = off.getContext('2d');
  const og = ox.createLinearGradient(0, 0, 32, 32); og.addColorStop(0, '#0af'); og.addColorStop(1, '#fa0'); ox.fillStyle = og; ox.fillRect(0, 0, 32, 32);
  out.offRead = b64(ox.getImageData(0, 0, 32, 32).data);
  const t4 = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t4);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, off.transferToImageBitmap());
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t4, 0);
  const xr = new Uint8Array(32 * 32 * 4); gl.readPixels(0, 0, 32, 32, gl.RGBA, gl.UNSIGNED_BYTE, xr); out.texTransfer = b64(xr);
  // decodeAudioData of an embedded 16-bit WAV, and a script-created AudioBuffer (a known-answer audio trap)
  const n = 2048, wav = new DataView(new ArrayBuffer(44 + 2 * n)), str = (o, s) => [...s].forEach((ch, i) => wav.setUint8(o + i, ch.charCodeAt(0)));
  str(0, 'RIFF'); wav.setUint32(4, 36 + 2 * n, true); str(8, 'WAVEfmt '); wav.setUint32(16, 16, true); wav.setUint16(20, 1, true);
  wav.setUint16(22, 1, true); wav.setUint32(24, 44100, true); wav.setUint32(28, 88200, true); wav.setUint16(32, 2, true);
  wav.setUint16(34, 16, true); str(36, 'data'); wav.setUint32(40, 2 * n, true);
  for (let i = 0; i < n; i++) wav.setInt16(44 + 2 * i, Math.round(Math.sin(i / 5) * 20000 + i), true);
  const decoded = await new OfflineAudioContext(1, n, 44100).decodeAudioData(wav.buffer);
  out.decoded = Array.from(decoded.getChannelData(0));
  const trap = new AudioBuffer({length: 100, sampleRate: 44100}), want = Float32Array.from({length: 100}, (_, i) => Math.sin(i) / 3);
  trap.copyToChannel(want, 0); out.trapExact = trap.getChannelData(0).every((v, i) => v === want[i]);
  return out;
}"""


async def test_t9_compute_paths_stay_exact(port):
    """What a page computes stays exact: FBO, float and integer reads, PBOs, decoded and script-made audio. A 2D canvas
    used as a source (texImage2D of the canvas, of createImageBitmap(canvas)) is exact with the seed alone; with
    --lds-farbling-readback on a build with noise_source_snapshot (patch 0079) it is what getImageData of
    the canvas gives (the model's 2D rules), so readPixels of the texture agrees with the canvas's reads and exports,
    while the page's own FBO renders stay exact; with noise_source_transfer a 2D OffscreenCanvas's
    transferToImageBitmap as well."""
    dev, prof = await evaluate(port, COMPUTE)
    for res in (dev, prof):
        assert res["fboExact"] and res["floatExact"] and res["intExact"] and res["trapExact"], res
    for key in ("pbo", "texCanvas", "texBitmap", "srcRead", "texTransfer", "offRead", "decoded"):
        assert prof[key] == dev[key], key
    assert dev["texCanvas"] == dev["texBitmap"] == dev["srcRead"]
    assert dev["texTransfer"] == dev["offRead"]
    assert dev["none"] == prof["none"] == [True, 0x0502]
    assert len(set(dev["decoded"])) > 1000
    if "noise_source_snapshot" in _features():
        (rb,) = await evaluate(port, COMPUTE, (SEED_A,), "--lds-farbling-readback")
        want = exported(unb64(dev["srcRead"]), 32, 32, SEED_A, "2d")
        assert unb64(rb["srcRead"]) == unb64(rb["texCanvas"]) == unb64(rb["texBitmap"]) == want
        assert rb["pbo"] == dev["pbo"] and rb["fboExact"] and rb["floatExact"]
        if "noise_source_transfer" in _features():  # a 2D OffscreenCanvas's transferToImageBitmap too
            off = exported(unb64(dev["offRead"]), 32, 32, SEED_A, "2d")
            assert unb64(rb["offRead"]) == unb64(rb["texTransfer"]) == off


async def test_t10_audio_rules(port):
    base = await baseline(port)
    res = await run(port, SEED_A)
    data, dev = res["audio"]["data"], base["audio"]["data"]
    assert data == res["audio"]["copy"] == R.noise_audio(dev, SEED_A)
    assert all(abs(v) <= 1 for v in data) and len(set(data)) <= len(set(dev))
    assert all(v == d or abs(v - d) < abs(d) * 2**-15 for v, d in zip(data, dev, strict=True))
    an = res["analyser"]
    assert an["ft"] == an["rendered"] == R.noise_audio(base["analyser"]["rendered"], SEED_A)  # from projected input

    def byte(v: float) -> int:  # RealtimeAnalyser: 128 * (v + 1) in float, clamped, truncated
        s = 128 * struct.unpack("<f", struct.pack("<f", v + 1))[0]
        return int(min(255, max(0, s)))

    assert an["bt"] == [byte(v) for v in an["ft"]]
    assert an["ff"] != base["analyser"]["ff"] and len(an["ff"]) == 512


# ---- Distinct per profile, and limitation L1 ---------------------------------------------------------------------

FP = """async () => { LIB
  const r = {};
  for (const name of ['text', 'geom']) { const [w, h, draw] = IMAGES[name], c = canvas(w, h); draw(c.getContext('2d'), w, h);
    r[name] = {png: c.toDataURL(), img: pixels(c), w, h}; }
  const gc = canvas(64, 64), gl = gc.getContext('webgl', {preserveDrawingBuffer: true}); loopGL(gl);
  const px = new Uint8Array(64 * 64 * 4); gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
  r.gl = {png: gc.toDataURL(), px: b64(px), ref: glRef(gc)};
  const sub = new Uint8Array(17 * 42 * 4); gl.readPixels(20, 10, 17, 42, gl.RGBA, gl.UNSIGNED_BYTE, sub); r.sub = b64(sub);
  const a = await offlineRender(); r.audio = a.sum; r.audioData = a.data;
  // nearest-neighbour x2 upscale of the text image, then exported (L1)
  const [w, h] = IMAGES.text, src = canvas(w, h); fpText(src.getContext('2d'));
  const up = canvas(2 * w, 2 * h), ux = up.getContext('2d'); ux.imageSmoothingEnabled = false; ux.drawImage(src, 0, 0, 2 * w, 2 * h);
  r.upscaled = [pixels(up), up.toDataURL()];
  return r;
}""".replace("LIB", LIB)


def mask_audio(samples: list[float]) -> list[int]:
    """Float32 bits with the low 8 mantissa bits cleared (L1 for audio)."""
    return [struct.unpack("<I", struct.pack("<f", v))[0] & ~0xFF for v in samples]


async def test_t11_profiles_differ_and_l1_is_recorded(port):
    seeds = [hashlib.sha256(str(i).encode()).hexdigest()[:32] for i in range(8)]
    dev, *res = await evaluate(port, FP, (None, *seeds))
    for key in (lambda r: r["text"]["png"] + r["geom"]["png"], lambda r: r["audio"], lambda r: r["gl"]["png"]):
        values = [key(r) for r in res]
        assert len(set(values)) == 8 and key(dev) not in values
    for r, seed in zip(res, seeds, strict=True):
        for name in ("text", "geom"):
            img = unb64(r[name]["img"])
            assert img == unb64(dev[name]["img"])
            assert decoded(r[name]["png"]) == exported(img, r[name]["w"], r[name]["h"], seed, "2d")
        assert r["gl"]["ref"] == dev["gl"]["ref"]
        assert unb64(r["gl"]["px"]) == R.noise_pixels(unb64(dev["gl"]["px"]), 64, 64, seed, "webgl")
        assert decoded(r["gl"]["png"]) == exported(decoded(dev["gl"]["png"]), 64, 64, seed, "webgl")
        # L1: before profile_noise_v4 an adaptive script that masks the low bits recovers the device value; with
        # v4's keyed pairs it does not
        same = not V4
        assert (M.mask_lsb(decoded(r["text"]["png"]) + decoded(r["geom"]["png"])) ==
                M.mask_lsb(decoded(dev["text"]["png"]) + decoded(dev["geom"]["png"]))) is same  # fmt: skip
        assert (M.mask_lsb(unb64(r["gl"]["px"])) == M.mask_lsb(unb64(dev["gl"]["px"]))) is same
        assert r["upscaled"][1] == dev["upscaled"][1] and decoded(r["upscaled"][1]) == unb64(r["upscaled"][0])
        assert (mask_audio(r["audioData"]) == mask_audio(dev["audioData"])) is same
        assert r["audioData"] != dev["audioData"]
    if V4:  # the share model below is bit 0's; v4's pairs depend on the seed (tests/unit/test_noise_model.py)
        return
    # The model over many profiles, on this host's device images: distinctness and the unchanged share.
    text, geom = (unb64(dev[n]["img"]) for n in ("text", "geom"))
    tc, gc = M.candidates(text, 240, 60, "2d"), M.candidates(geom, 122, 110, "2d")
    n, outs, unchanged = 20000, set(), 0
    for i in range(n):
        key = M.pixel_key(f"{i:032x}")
        t = M.apply(text, tc, key, "2d")
        unchanged += t == text
        outs.add(hashlib.sha256(t + M.apply(geom, gc, key, "2d")).digest())

    def p_change(img: bytes, i: int, mask: int) -> float:  # bit set to 0 or 1: no change only if all LSBs equal it
        lsbs = {img[4 * i + c] & 1 for c in range(3) if mask >> c & 1}
        return 0.5 if len(lsbs) == 1 else 1.0

    p = math.prod(1 - p_change(text, i, m) / 32 for i, (m, _) in tc.items())
    sigma = math.sqrt(n * p * (1 - p))
    assert abs(unchanged - n * p) <= 3 * sigma + 1, (unchanged, n * p, sigma)
    assert len(outs) >= n - 2, len(outs)
    print(
        f"T11: {len(tc)} text and {len(gc)} geometry candidates; text unchanged {unchanged}/{n} "
        f"(expected {n * p:.1f}, model 0.885%); text+geometry distinct {len(outs)}/{n}"
    )


# ---- profile_noise_v3: translucent pixels, VideoFrame(canvas).copyTo, float16 ------------------

needs_v3 = pytest.mark.skipif(not V3, reason="build without profile_noise_v3")

# Text and emoji on a transparent background, as fingerprinting libraries draw them (a text without its opaque
# box, an emoji row, a pangram); written for these tests after what those libraries draw, not their code.
TRANSLUCENT_PROBES = r"""
const TEXT = 'Cwm fjordbank gly \u{1F603}';
const PROBES = {
  wideText: [240, 60, x => { x.textBaseline = 'alphabetic'; x.fillStyle = '#069'; x.font = '11pt "Times New Roman"';
    x.fillText(TEXT, 2, 15); x.fillStyle = 'rgba(102, 204, 0, 0.2)'; x.font = '18pt Arial'; x.fillText(TEXT, 4, 45); }],
  emojiRow: [200, 40, x => { x.font = '20px sans-serif'; x.textBaseline = 'top';
    x.fillText('\u{1F600}\u{2639}\u{1F916}\u{1F436}\u{1F308}\u{1F680}\u{2615}\u{1F3B2}', 2, 4); }],
  shortText: [200, 30, x => { x.font = '14px serif'; x.textBaseline = 'top'; x.fillText('Sphinx of black quartz, judge my vow', 2, 4); }],
  emoji: [32, 32, x => { x.font = '24px sans-serif'; x.textBaseline = 'top'; x.fillText('\u{1F603}', 2, 2); }],
};
"""

TRANSLUCENT = """async () => { LIB PROBES_SRC
  const out = {};
  for (const [name, [w, h, draw]] of Object.entries(PROBES)) {
    const c = canvas(w, h); draw(c.getContext('2d'));
    const png = c.toDataURL(), img = new Image(); img.src = png; await img.decode();
    const again = canvas(w, h); again.getContext('2d').drawImage(img, 0, 0);
    const big = canvas(w + 12, h + 8); big.getContext('2d').drawImage(c, 5, 3);
    const m = canvas(w, h), mx = m.getContext('2d'); mx.translate(w, 0); mx.scale(-1, 1); mx.drawImage(c, 0, 0);
    out[name] = {w, h, img: pixels(c), png, png2: c.toDataURL(), blob: await blobURL(await toBlob(c)),
                 drawn: pixels(again), again: again.toDataURL(), surround: big.toDataURL(),
                 mirror: pixels(m), mirrorPng: m.toDataURL()};
  }
  return out;
}""".replace("PROBES_SRC", TRANSLUCENT_PROBES).replace("LIB", LIB)


def drawn_back(export: bytes, img: bytes) -> bytes:
    """getImageData of an export drawn into a canvas: its opaque pixels, and the device's translucent ones (the
    translucent rule keeps premultiplied values)."""
    return b"".join(export[i : i + 4] if export[i + 3] == 255 else img[i : i + 4] for i in range(0, len(img), 4))


@needs_v3
async def test_t18_text_and_emoji_on_a_transparent_background_differ_per_profile(port):
    """P4, a limitation of v2: content without opaque pixels exported exactly for every profile. The translucent
    rule changes it, by at most 1 per channel and never in premultiplied value: an export drawn into a canvas gives
    getImageData's pixels back and exports the same again; copies into a transparent surround and mirrors agree."""
    seeds = [SEED_A, SEED_B, *(hashlib.sha256(f"t18-{i}".encode()).hexdigest()[:32] for i in range(6))]
    dev, *res = await evaluate(port, TRANSLUCENT, (None, *seeds))
    for name, d in dev.items():
        w, h, img = d["w"], d["h"], unb64(d["img"])
        assert decoded(d["png"]) == decoded(d["blob"]) == img, name  # device mode: getImageData's pixels
        pngs = set()
        for r, seed in zip(res, seeds, strict=True):
            p = r[name]
            assert unb64(p["img"]) == img, name
            want = exported(img, w, h, seed, "2d")
            assert want != img and decoded(p["png"]) == decoded(p["blob"]) == want and p["png"] == p["png2"], name
            check_change(img, want, w, h, "2d", name, seed)
            assert unb64(p["drawn"]) == drawn_back(want, img) and decoded(p["again"]) == want, name
            assert crop(decoded(p["surround"]), w + 12, 5, 3, w, h) == want, name
            assert unb64(p["mirror"]) == mirror(img, w, h) and decoded(p["mirrorPng"]) == mirror(want, w, h), name
            pngs.add(p["png"])
        assert len(pngs) == len(seeds) and d["png"] not in pngs, name


COPY_TO = """async () => { LIB
  const copy = async (vf, opt = {}) => { const b = new Uint8Array(vf.allocationSize(opt)); await vf.copyTo(b, opt); return b64(b); };
  const make = {
    // a gradient, which has the 2D rule's candidates on every host (text on a Mac host had none: T19 found no change)
    '2d': () => { const [w, h, draw] = IMAGES.full, c = canvas(w, h); draw(c.getContext('2d'), w, h); return c; },
    'webgl': () => { const c = canvas(64, 64); drawGL(c.getContext('webgl', {preserveDrawingBuffer: true})); return c; },
    'offscreen': () => { const c = new OffscreenCanvas(100, 50); fullBleed(c.getContext('2d'), 100, 50); return c; },
  };
  const worker = new Worker(URL.createObjectURL(new Blob([LIB_JSON + `;
    onmessage = async e => { const vf = e.data, b = new Uint8Array(vf.allocationSize()); await vf.copyTo(b); postMessage(b64(b)); };`])));
  const out = {};
  for (const [name, f] of Object.entries(make)) {
    const c = f(), vf = new VideoFrame(c, {timestamp: 0}), w = vf.codedWidth, h = vf.codedHeight;
    const d = canvas(w, h); d.getContext('2d').drawImage(vf, 0, 0);
    const padded = new Uint8Array(16 + h * (4 * w + 8)).fill(0x77);
    await vf.copyTo(padded, {layout: [{offset: 16, stride: 4 * w + 8}]});
    const wrapped = new VideoFrame(vf, {timestamp: 1, visibleRect: {x: 4, y: 2, width: w - 8, height: h - 4}});
    const moved = vf.clone(), inWorker = new Promise(r => { worker.onmessage = e => r(e.data); });
    worker.postMessage(moved, [moved]);
    out[name] = {w, h, format: vf.format, full: await copy(vf), rgba: await copy(vf, {format: 'RGBA'}),
      bgra: await copy(vf, {format: 'BGRA'}), sub: await copy(vf, {rect: {x: 10, y: 5, width: 40, height: 20}}),
      clone: await copy(vf.clone()), same: await copy(new VideoFrame(vf, {timestamp: 2})), wrapped: await copy(wrapped),
      padded: b64(padded), worker: await inWorker, drawn: pixels(d),
      png: c.toDataURL ? c.toDataURL() : await blobURL(await c.convertToBlob())};
  }
  return out;
}""".replace("LIB_JSON", json.dumps(LIB)).replace("LIB", LIB)


def swap_rb(rgba: bytes) -> bytes:
    out = bytearray(rgba)
    out[0::4], out[2::4] = rgba[2::4], rgba[0::4]
    return bytes(out)


def frame_model(data: bytes, w: int, h: int, fmt: str, seed: str, rule: str) -> bytes:
    """copyTo of a canvas's frame: the pixel rule (no translucent rule: the bytes may be premultiplied)."""
    if fmt.startswith("BGR"):
        return swap_rb(R.noise_pixels(swap_rb(data), w, h, seed, rule))
    return R.noise_pixels(data, w, h, seed, rule)


@needs_v3
async def test_t19_video_frame_copy_to_exports_like_the_canvas(port):
    """P4: VideoFrame(canvas).copyTo gets the canvas's pixel rule, decided over the whole frame: any rect, layout,
    clone, wrapper and a worker's copy agree, on opaque pixels with the canvas's toDataURL; the frame itself and
    drawImage(frame) stay exact. The same on another site and after a relaunch."""
    dev, prof, again = await evaluate(port, COPY_TO, (None, SEED_A, SEED_A))
    (other_site,) = await evaluate(port, COPY_TO, (SEED_A,), host="b.test")
    assert again == prof and other_site == prof
    for name, rule in (("2d", "2d"), ("webgl", "webgl"), ("offscreen", "2d")):
        d, p, w, h = dev[name], prof[name], dev[name]["w"], dev[name]["h"]
        assert p["drawn"] == d["drawn"] and p["format"] == d["format"], name
        for key, fmt in (("full", d["format"]), ("rgba", "RGBA"), ("bgra", "BGRA")):
            want = frame_model(unb64(d[key]), w, h, fmt, SEED_A, rule)
            assert unb64(p[key]) == want != unb64(d[key]), (name, key)
            check_change(
                unb64(d[key]) if fmt == "RGBA" else swap_rb(unb64(d[key])),
                want if fmt == "RGBA" else swap_rb(want),
                w,
                h,
                rule,
                name,
                SEED_A,
            )
        full = unb64(p["full"])
        assert unb64(p["sub"]) == crop(full, w, 10, 5, 40, 20), name
        assert p["clone"] == p["same"] == p["worker"] == p["full"], name
        assert unb64(p["wrapped"]) == crop(full, w, 4, 2, w - 8, h - 4), name
        padded, stride = unb64(p["padded"]), 4 * w + 8
        assert padded[:16] == b"\x77" * 16, name
        for y in range(h):
            row = padded[16 + y * stride : 16 + (y + 1) * stride]
            assert row[: 4 * w] == full[4 * w * y : 4 * w * (y + 1)] and row[4 * w :] == b"\x77" * 8, (name, y)
        png = decoded(p["png"])
        assert opaque(unb64(p["rgba"])) == opaque(png), name  # the export rule on the same opaque pixels


FLOAT16 = """async () => { LIB
  const draw = c => { const x = c.getContext('2d', {colorType: 'float16'}); fullBleed(x, c.width, c.height);
    x.fillStyle = 'rgba(0, 120, 200, 0.5)'; x.fillRect(10, 10, 30, 20); return x; };
  const c = canvas(100, 50), x = draw(c), off = new OffscreenCanvas(100, 50); draw(off);
  return {colorType: x.getContextAttributes().colorType, png: c.toDataURL(), png2: c.toDataURL(),
          blob: await blobURL(await toBlob(c)), off: await blobURL(await off.convertToBlob()), jpeg: c.toDataURL('image/jpeg')};
}""".replace("LIB", LIB)


@needs_v3
async def test_t20_float16_canvases_export_with_the_16_bit_rule(port):
    """P2 (limitation L7 of v2: float16 exports were exact): the 16-bit PNG of a float16 canvas gets the pixel rule on
    its samples, by at most 1 in 65535; JPEG keeps 8 bits per channel, where such a change cannot show: exact."""
    dev, prof = await evaluate(port, FLOAT16)
    assert dev["colorType"] == "float16"
    assert prof["png"] == prof["png2"] and prof["jpeg"] == dev["jpeg"]
    for key in ("png", "blob", "off"):  # each against the same call in device mode (they unpremultiply differently)
        w, h, samples = M.decode_png16(dev[key])
        want = R.noise_pixels16(samples, w, h, SEED_A, "2d")
        assert want != samples and all(abs(a - b) <= 1 for a, b in zip(want, samples, strict=True)), key
        assert M.decode_png16(prof[key]) == (w, h, want), key


DISTINCT = """async () => { LIB PROBES_SRC
  const out = {};
  for (const [name, [w, h, draw]] of Object.entries(PROBES)) { const c = canvas(w, h); draw(c.getContext('2d')); out[name] = c.toDataURL(); }
  const [w, h, draw] = IMAGES.text, c = canvas(w, h); draw(c.getContext('2d'), w, h); out.wideTextBox = c.toDataURL();
  const vf = new VideoFrame(c, {timestamp: 0}), b = new Uint8Array(vf.allocationSize()); await vf.copyTo(b); out.copyTo = b64(b);
  out.pixels = {wideTextBox: pixels(c), copyTo: out.copyTo, format: vf.format};
  for (const [name, [pw, ph, pdraw]] of Object.entries(PROBES)) { const p = canvas(pw, ph); pdraw(p.getContext('2d')); out.pixels[name] = pixels(p); }
  return out;
}""".replace("PROBES_SRC", TRANSLUCENT_PROBES).replace("LIB", LIB)


@needs_v3
@pytest.mark.slow
async def test_t21_exports_differ_across_1000_profiles(port):
    """P4's measurement on the real build: one launch per profile (LDS_NOISE_PROFILES, default 1000), the share of
    distinct export hashes of fingerprinting-style probes and of a copyTo, each export equal to the
    model of the device's pixels."""
    from playwright.async_api import async_playwright

    n = int(os.environ.get("LDS_NOISE_PROFILES", "1000"))
    seeds = [hashlib.sha256(f"t21-{i}".encode()).hexdigest()[:32] for i in range(n)]
    gate = asyncio.Semaphore(4)

    async def one(pw, seed: str | None) -> dict:
        async with gate:
            browser = await launch(pw, port, seed)
            try:
                page = await browser.new_page()
                await page.goto(f"http://a.test:{port}/")
                return await page.evaluate(DISTINCT)
            finally:
                await browser.close()

    async with async_playwright() as pw:
        dev = await one(pw, None)
        res = await asyncio.gather(*(one(pw, s) for s in seeds))
    sizes = {"wideTextBox": IMAGES_SIZES["text"], **{k: v for k, v in PROBE_SIZES.items()}}
    lines = []
    for name, (w, h) in sizes.items():
        img = unb64(dev["pixels"][name])
        opaque_only = set()
        for r, seed in zip(res, seeds, strict=True):
            assert decoded(r[name]) == exported(img, w, h, seed, "2d"), (name, seed)
            opaque_only.add(R.noise_pixels(img, w, h, seed, "2d"))
        distinct = len({r[name] for r in res} - {dev[name]})
        lines.append(
            f"{name} {w}x{h}: {distinct}/{n} distinct and not the device's (v2 rule alone: "
            f"{len(opaque_only - {img})}/{n})"
        )
        assert distinct >= 0.999 * n, lines[-1]
    w, h = IMAGES_SIZES["text"]
    frame = unb64(dev["copyTo"])
    models = set()
    for r, seed in zip(res, seeds, strict=True):
        models.add(want := frame_model(frame, w, h, dev["pixels"]["format"], seed, "2d"))
        assert unb64(r["copyTo"]) == want, seed
    distinct = len({r["copyTo"] for r in res} - {dev["copyTo"]})
    lines.append(f"copyTo {w}x{h}: {distinct}/{n} distinct and not the device's")
    assert distinct == len(models - {frame}), lines[-1]  # exactly the v2 rule's share on this frame
    # opaque content: the v2 rule (Linux's fonts: about 0.9 % of seeds change nothing); the share depends on the
    # text's edge pixels, so another system's fonts (a Mac's Times New Roman and Apple Color Emoji) give another
    if sys.platform == "linux":
        assert distinct >= 0.98 * n, lines[-1]
    print("T21: " + "; ".join(lines))


IMAGES_SIZES = {"text": (240, 60)}
PROBE_SIZES = {"wideText": (240, 60), "emojiRow": (200, 40), "shortText": (200, 30), "emoji": (32, 32)}


# ---- Nothing visible to scripts ---------------------------------------------------------------------------------

NATIVE_CHECK = """() => {
  const fns = [HTMLCanvasElement.prototype.toDataURL, HTMLCanvasElement.prototype.toBlob, OffscreenCanvas.prototype.convertToBlob,
               WebGLRenderingContext.prototype.readPixels, WebGL2RenderingContext.prototype.readPixels,
               CanvasRenderingContext2D.prototype.getImageData, AudioBuffer.prototype.getChannelData,
               OfflineAudioContext.prototype.startRendering, AnalyserNode.prototype.getFloatTimeDomainData];
  const cyclic = f => { try { Object.setPrototypeOf(f, f); return 'no error'; } catch (e) { return e.constructor.name + ': ' + e.message; } };
  return fns.map(f => [Function.prototype.toString.call(f), cyclic(f)]);
}"""


async def test_t12_nothing_visible_to_scripts(port):
    dev, prof = await evaluate(port, NATIVE_CHECK)
    assert prof == dev
    for source, cyclic in prof:
        assert source.endswith("() { [native code] }") and "Cyclic" in cyclic, (source, cyclic)


# ---- Performance --------------------------------------------------------------------------------------------------

PERF = """async ([size, kind]) => {
  const c = document.createElement('canvas'); c.width = c.height = size; const x = c.getContext('2d');
  if (kind === 'dem') {
    const d = x.createImageData(size, size);
    for (let y = 0; y < size; y++) for (let i = 0; i < size; i++) { const e = 32768 + Math.sin(i / 37) * Math.cos(y / 41) * 4000 + i * y / 50, j = 4 * (y * size + i);
      d.data[j] = e >> 8; d.data[j + 1] = e & 255; d.data[j + 2] = (e * 256) & 255; d.data[j + 3] = 255; }
    x.putImageData(d, 0, 0);
  } else {
    const g = x.createLinearGradient(0, 0, size, size); g.addColorStop(0, '#102030'); g.addColorStop(0.5, '#f0a050'); g.addColorStop(1, '#3060c0');
    x.fillStyle = g; x.fillRect(0, 0, size, size); x.fillStyle = '#fff'; x.font = (size / 20) + 'px Arial';
    for (let i = 1; i < 20; i++) x.fillText('LDS noise 1.0 <canvas>', 5, i * size / 20);
  }
  // the same content in a WebGL canvas's default framebuffer, read with readPixels
  const gl = Object.assign(document.createElement('canvas'), {width: size, height: size}).getContext('webgl2', {preserveDrawingBuffer: true, antialias: false});
  const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, c);
  gl.bindFramebuffer(gl.READ_FRAMEBUFFER, gl.createFramebuffer());
  gl.framebufferTexture2D(gl.READ_FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
  gl.blitFramebuffer(0, 0, size, size, 0, 0, size, size, gl.COLOR_BUFFER_BIT, gl.NEAREST); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  const px = new Uint8Array(size * size * 4), off = new OffscreenCanvas(size, size); off.getContext('2d').drawImage(c, 0, 0);
  const t = {toDataURL: [], toBlobSync: [], convertToBlobSync: [], readPixels: [], readPixelsPart: []};
  for (let k = 0; k < 15; k++) {
    let s = performance.now(); c.toDataURL(); t.toDataURL.push(performance.now() - s);
    let done; const p = new Promise(r => { done = r; });
    s = performance.now(); c.toBlob(done); t.toBlobSync.push(performance.now() - s); await p;
    s = performance.now(); const q = off.convertToBlob(); t.convertToBlobSync.push(performance.now() - s); await q;
    s = performance.now(); gl.readPixels(0, 0, size, size, gl.RGBA, gl.UNSIGNED_BYTE, px); t.readPixels.push(performance.now() - s);
    // a read of part of the buffer reads 1 pixel more on every side in profile mode
    s = performance.now(); gl.readPixels(1, 1, size - 2, size - 2, gl.RGBA, gl.UNSIGNED_BYTE, px); t.readPixelsPart.push(performance.now() - s);
  }
  return t;
}"""

PERF_AUDIO = """async () => {
  const t = [];
  for (let k = 0; k < 15; k++) {
    const s = performance.now(), ctx = new OfflineAudioContext(2, 48000, 48000), o = ctx.createOscillator(), n = ctx.createDynamicsCompressor();
    o.type = 'sawtooth'; o.connect(n); n.connect(ctx.destination); o.start();
    const b = await ctx.startRendering(); b.getChannelData(0); b.getChannelData(1); t.push(performance.now() - s);
  }
  return t;
}"""


# The page's timer resolution: the smallest step performance.now() takes.
TIMER = """() => { let step = Infinity, last = performance.now();
  for (let i = 0; i < 1e6; i++) { const now = performance.now(); if (now > last) { step = Math.min(step, now - last); last = now; } }
  return step; }"""
# 16 rounds: with 8 the median of 64 ratios of the same build swung from x0.991 to x1.050 between two runs on a
# quiet host (a render is ~4 ms; the rule's own cost ~27 us, 0.7 %), so a run could fail on noise alone
AUDIO_ROUNDS, AUDIO_BLOCKS = 16, 8


def _avx512() -> bool:
    """The CPU has what patch 0007's AVX-512 pixel loops use (F, BW, DQ, VL); the readPixels bound is gated on it."""
    from lds.runtime.browser import emulation  # /proc/cpuinfo, CPUID on Windows

    return {"avx512f", "avx512bw", "avx512dq", "avx512vl"} <= emulation.host_cpu_flags()


@pytest.mark.slow
@pytest.mark.timing
async def test_t14_performance(port):
    """The speed criteria; every value is a median of 15 runs.

    - readPixels of the default framebuffer adds at most 2 ns per pixel read, on a CPU with AVX-512 (F, BW, DQ, VL);
      the ratios are printed next to it (targets: whole buffer x2.0, part x2.5). Without AVX-512 it is only printed.
    - toDataURL: at most x2.0.
    - The synchronous part of toBlob/convertToBlob: at most x1.1, or slower by no more than the page's timer
      resolution (measured and printed: 0.1 ms in a page that is not cross-origin isolated).
    - A 1 s stereo 48 kHz offline render plus read: at most x1.05, timed in a cross-origin isolated page (Chrome's
      5 us timer: the 0.1 ms one is 2.4 % of the 4 ms render).
    Canvas rows: device and profile launches alternate (two of each) and the lower median of each counts. Audio:
    AUDIO_ROUNDS rounds of a device and a profile launch next to each other (which one goes first alternates), each
    rendering AUDIO_BLOCKS blocks of 15; every profile block's median is divided by the same block's median in the
    device launch of its round, and the median of these ratios counts, so load that drifts between launches cancels.
    """
    from playwright.async_api import async_playwright

    med: dict[tuple, list[float]] = {}
    timers, audio = [], []
    async with async_playwright() as pw:
        for seed in (None, SEED_A, None, SEED_A):
            browser = await launch(pw, port, seed)
            try:
                page, _ = await open_page(browser, port)
                timers.append(await page.evaluate(TIMER))
                for size in (1000, 4096):
                    for kind in ("text", "dem"):
                        for op, values in (await page.evaluate(PERF, [size, kind])).items():
                            med.setdefault((seed, size, kind, op), []).append(statistics.median(values))
            finally:
                await browser.close()
        for r in range(AUDIO_ROUNDS):
            blocks = {}
            for seed in (None, SEED_A) if r % 2 == 0 else (SEED_A, None):
                browser = await launch(pw, port, seed)
                try:  # crossOriginIsolated: a 5 us timer (0.1 ms, 2.4 % of a render, otherwise)
                    page = await browser.new_page()
                    await page.goto(f"http://a.test:{port}/?isolated")
                    blocks[seed] = [statistics.median(await page.evaluate(PERF_AUDIO)) for _ in range(AUDIO_BLOCKS)]
                finally:
                    await browser.close()
            audio += [prof / dev for dev, prof in zip(blocks[None], blocks[SEED_A], strict=True)]
    best = {k: min(v) for k, v in med.items()}
    timer, gated = min(timers), _avx512()
    report, failures = [], []
    for (seed, size, kind, op), value in sorted(best.items(), key=str):
        if seed is None:
            continue
        dev = best[(None, size, kind, op)]
        ratio = value / max(dev, 1e-3)
        line = f"{size}/{kind}/{op}: device {dev:.2f} ms, profile {value:.2f} ms, x{ratio:.2f}"
        if op.startswith("readPixels"):
            added = (value - dev) * 1e6 / (size * size if op == "readPixels" else (size - 2) ** 2)
            target = 2.0 if op == "readPixels" else 2.5
            line += f" (target x{target}{', over' if ratio > target else ''}), {added:+.2f} ns per pixel read"
            line += " (limit 2.0)" if gated else " (limit 2.0 not gated: no AVX-512)"
            bad = gated and added > 2.0
        elif op == "toDataURL":
            line += " (limit x2.0)"
            bad = ratio > 2.0
        else:  # the synchronous part of toBlob/convertToBlob
            line += f" (limit x1.1, or at most the timer resolution {timer:.3f} ms slower)"
            bad = ratio > 1.1 and value - dev > timer * 1.5  # whole ticks: steps carry ~6e-8 float error
        report.append(line)
        if bad:
            failures.append(line)
    ratio = statistics.median(audio)
    report.append(
        f"audio: x{ratio:.3f} (limit x1.05; median of {len(audio)} profile/device ratios of paired medians of 15, "
        f"range x{min(audio):.2f}-{max(audio):.2f})"
    )
    if ratio > 1.05:
        failures.append(report[-1])
    print("T14:\n" + "\n".join(report))
    assert not failures, failures


# ---- Static delay (CPU throttling) ------------------------------------------------------------------------------

LOOP = """() => { const s = performance.now(); let x = 0; for (let i = 0; i < 3e7; i++) x += Math.sqrt(i); return performance.now() - s; }"""


@pytest.mark.timing
async def test_t15_cpu_throttling_is_independent_of_the_noise(port):
    """The throttling itself, set here with Emulation.setCPUThrottlingRate over CDP as LDS does: its ratio, that it
    stays across reload and cross-site navigation, and that it changes no export or audio value. Not covered here:
    LDS's per-profile cpu_throttling_rate and the supervisor re-applying it (the backend's tests)."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch(pw, port, SEED_A)
        try:
            page, _ = await open_page(browser, port)
            cdp = await page.context.new_cdp_session(page)
            fp1 = await page.evaluate(FP)
            plain = statistics.median([await page.evaluate(LOOP) for _ in range(3)])
            await cdp.send("Emulation.setCPUThrottlingRate", {"rate": 3})
            ratios = [statistics.median([await page.evaluate(LOOP) for _ in range(3)]) / plain]
            await page.reload()
            ratios.append(statistics.median([await page.evaluate(LOOP) for _ in range(3)]) / plain)
            fp3 = await page.evaluate(FP)
            await page.goto(f"http://b.test:{port}/")  # cross-site navigation
            ratios.append(statistics.median([await page.evaluate(LOOP) for _ in range(3)]) / plain)
            await cdp.send("Emulation.setCPUThrottlingRate", {"rate": 20})
            fp20 = await page.evaluate(
                "async () => { "
                + LIB
                + " return await Promise.race([offlineRender().then(r => r.sum), new Promise(r => setTimeout(() => r(-3), 1000))]); }"
            )
        finally:
            await browser.close()
    print(
        f"T15: rate 3 main-thread ratios (load, reload, cross-site) {[round(r, 2) for r in ratios]}; rate 20 audio {fp20}"
    )
    assert all(2.4 <= r <= 3.6 for r in ratios), ratios
    for key in ("text", "geom", "gl", "sub", "audio", "upscaled"):
        assert fp3[key] == fp1[key], key
    assert fp20 == fp1["audio"] != -3


# ---- Through LDS -----------------------------------------------------------------------------------------------


@pytest.fixture
def settings(settings, tmp_path):
    """The configured build is the same binary behind a wrapper whose lds-build.json has no profile_noise (like a
    site-keyed "farbling" build); LDS also finds the installed build with profile_noise in /opt."""
    old = tmp_path / "old-build"
    old.mkdir()
    chrome = old / NATIVE.name
    if sys.platform == "win32":  # no script runs as chrome.exe: the build's own files, hard-linked
        for src in NATIVE.parent.rglob("*"):
            if src.is_file() and src.name != "lds-build.json":
                (old / src.relative_to(NATIVE.parent)).parent.mkdir(parents=True, exist_ok=True)
                os.link(src, old / src.relative_to(NATIVE.parent))
    else:
        chrome.write_text(f'#!/bin/sh\nexec "{NATIVE}" "$@"\n')
        chrome.chmod(0o755)
    meta = json.loads(lds_build_json(NATIVE).read_text())
    meta["features"] = [f for f in meta["features"] if f != "profile_noise"] + ["farbling"]
    meta["chrome_sha256"] = hashlib.sha256(chrome.read_bytes()).hexdigest()  # LDS trusts the wrapper's list
    (old / "lds-build.json").write_text(json.dumps(meta))
    settings.chromium_path = chrome
    return settings


@pytest.mark.skipif(
    "profile_noise" not in (lds_patch_info(NATIVE) or {}).get("features", []),
    reason="LDS does not trust this build's lds-build.json (chrome_sha256 is not the binary's)",
)
async def test_t16_profile_mode_fails_closed_without_profile_noise(api, tmp_path, monkeypatch):
    chromium_or_skip()
    real = discovery.candidate_paths  # LDS_NATIVE_CHROME may point outside /opt/lds-chromium-*
    monkeypatch.setattr(discovery, "candidate_paths", lambda extra=None: real([*(extra or []), NATIVE]))
    builds = {b["path"]: b for b in (await api.post("/browser-builds/refresh")).json()}
    new, old = builds.get(str(NATIVE.resolve())), builds.get(str((tmp_path / "old-build" / NATIVE.name).resolve()))
    assert new and old, sorted(builds)
    assert "unverified" not in old["lds_patch"], old  # refused for lacking profile_noise, not as unverified
    for build, ok in ((old, False), (new, True)):
        p = (
            await api.post(
                "/profiles",
                json={"name": f"noise-{ok}", "environment": {"noise": "profile"}, "browser_build_id": build["id"]},
            )
        ).json()
        seed = p["environment"]["noise_seed"]
        assert seed and len(seed) == 32
        r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
        if not ok:  # a build without profile_noise never gets a seed: the start fails closed
            assert r.status_code == 422 and r.json()["code"] == "noise_unsupported", r.text
            continue
        assert r.json()["status"] == "RUNNING", r.text
        try:
            cmdlines = []
            for proc in psutil.process_iter(["cmdline"]):  # every process's command line, as /proc shows them
                cmdlines.append("\0".join(proc.info["cmdline"] or ()).encode())
            if "switches_file" in lds_patch_info(NATIVE)["features"]:  # the seed reaches children by the 0600 file
                assert not any(seed.encode() in c for c in cmdlines)
                assert any(b"--type=renderer" in c for c in cmdlines)
            else:
                assert any(f"--lds-farbling-seed={seed}".encode() in c and b"--type=renderer" in c for c in cmdlines)
        finally:
            await api.post(f"/profiles/{p['id']}/stop")


# ---- Khronos WebGL conformance pages -------------------------------------------------------------------------------

KHRONOS_PAGES = [
    "conformance/rendering/point-size.html",
    "conformance/rendering/line-loop-tri-fan.html",
    "conformance/rendering/point-no-attributes.html",
    "conformance/rendering/simple.html",
    "conformance/rendering/triangle.html",
    "conformance/rendering/gl-clear.html",
    "conformance/reading/read-pixels-test.html",
    "conformance/reading/read-pixels-pack-alignment.html",
]
# the result line, wherever the page writes it (a description may itself mention "TEST COMPLETE")
KHRONOS_DONE = "() => /TEST COMPLETE: \\d+ PASS, \\d+ FAIL/.test(document.body?.innerText || '')"
KHRONOS_RESULT = (
    """() => document.body.innerText.match(/TEST COMPLETE: (\\d+) PASS, (\\d+) FAIL/).slice(1).map(Number)"""
)


@pytest.mark.slow
@pytest.mark.skipif(
    not all((KHRONOS / "sdk/tests" / p).is_file() for p in KHRONOS_PAGES),
    reason=f"no Khronos WebGL checkout in {KHRONOS}",
)
async def test_t17_khronos_pages_pass_for_50_profiles(port):
    """The unmodified Khronos WebGL conformance pages named in the spec, from a checkout outside the repository
    (KHRONOS), launched directly like the other tests here (not through the LDS runtime): every page passes as many
    checks as in device mode, with 0 failures, for 50 seeds."""
    from playwright.async_api import async_playwright

    seeds = [hashlib.sha256(f"cts{i}".encode()).hexdigest()[:32] for i in range(50)]
    results: dict[str | None, list] = {}
    async with async_playwright() as pw:
        for seed in (None, *seeds):
            browser = await launch(pw, port, seed)
            try:
                page = await browser.new_page()
                results[seed] = []
                for path in KHRONOS_PAGES:
                    await page.goto(f"http://a.test:{port}/sdk/tests/{path}")
                    await page.wait_for_function(KHRONOS_DONE, timeout=60000)
                    results[seed].append(await page.evaluate(KHRONOS_RESULT))
            finally:
                await browser.close()
    device = results.pop(None)
    assert all(passed > 0 and failed == 0 for passed, failed in device), device
    differ = {seed: r for seed, r in results.items() if r != device}
    print(
        f"T17: Khronos pages {dict(zip(KHRONOS_PAGES, device, strict=True))}; seeds differing from device: {len(differ)}"
    )
    assert not differ, differ


# Small checks written for this test after the Khronos WebGL conformance pages named in the spec (replicas, not those
# pages; they run without a Khronos checkout): each draws, reads the default framebuffer with readPixels and compares
# with the expected colours using the conformance suite's tolerance; it returns the failures.
CTS = """() => {
  const fails = [];
  const make = (w, h, opts) => { const c = document.createElement('canvas'); c.width = w; c.height = h;
    return c.getContext('webgl', Object.assign({antialias: false, preserveDrawingBuffer: true}, opts)); };
  const prog = (gl, vs, fs) => { const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
    const p = gl.createProgram(); gl.attachShader(p, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs));
    gl.bindAttribLocation(p, 0, 'pos'); gl.linkProgram(p); gl.useProgram(p); return p; };
  const buf = (gl, data) => { gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0); };
  const read = (gl, x, y, w, h) => { const p = new Uint8Array(w * h * 4); gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, p); return p; };
  const expect = (name, gl, x, y, w, h, color, tol = 0) => { const p = read(gl, x, y, w, h);
    for (let i = 0; i < w * h; i++) for (let c = 0; c < color.length; c++) if (Math.abs(p[4 * i + c] - color[c]) > tol) {
      fails.push(`${name}: (${x + i % w},${y + (i / w | 0)}) ${Array.from(p.subarray(4 * i, 4 * i + 4))} != ${color}`); return; } };
  const solid = 'precision mediump float; uniform vec4 col; void main() { gl_FragColor = col; }';
  // point-size: on the default (transparent) clear, a point at (0.4, 0.4) of size 1 lights pixel (1,1) only, size 2 all
  { const gl = make(2, 2); prog(gl, 'attribute vec2 pos; uniform float size; void main() { gl_PointSize = size; gl_Position = vec4(pos, 0.0, 1.0); }', solid);
    const range = gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE), loc = n => gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), n);
    gl.uniform4f(loc('col'), 1, 0, 0, 1); buf(gl, [0.4, 0.4]);
    for (const size of [1, 2]) { if (size > range[1]) continue; gl.clear(gl.COLOR_BUFFER_BIT);
      gl.uniform1f(loc('size'), size); gl.drawArrays(gl.POINTS, 0, 1);
      for (let y = 0; y < 2; y++) for (let x = 0; x < 2; x++) expect('point-size ' + size, gl, x, y, 1, 1, size === 2 || (x === 1 && y === 1) ? [255, 0, 0] : [0, 0, 0]); } }
  // line-loop-tri-fan: a fan and a loop over a 4x4 grid, checked against the cleared and the filled colour
  { const gl = make(16, 16); prog(gl, 'attribute vec2 pos; void main() { gl_Position = vec4(pos, 0.0, 1.0); }', solid);
    gl.uniform4f(gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), 'col'), 0, 1, 0, 1);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); buf(gl, [0, 0, -1, -1, 1, -1, 1, 1, -1, 1, -1, -1]); gl.drawArrays(gl.TRIANGLE_FAN, 0, 6);
    expect('tri-fan', gl, 0, 0, 16, 16, [0, 255, 0, 255]);
    gl.clear(gl.COLOR_BUFFER_BIT); buf(gl, [-0.5, -0.5, 0.5, -0.5, 0.5, 0.5, -0.5, 0.5]); gl.drawArrays(gl.LINE_LOOP, 0, 4);
    expect('line-loop inside', gl, 6, 6, 4, 4, [0, 0, 0, 255]); expect('line-loop outside', gl, 0, 0, 2, 2, [0, 0, 0, 255]); }
  // point-no-attributes, simple, triangle: drawing without attributes, a full-screen quad, a triangle's inside
  { const gl = make(4, 4); prog(gl, 'void main() { gl_PointSize = 4.0; gl_Position = vec4(0.0, 0.0, 0.0, 1.0); }', 'void main() { gl_FragColor = vec4(0.0, 1.0, 0.0, 1.0); }');
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.POINTS, 0, 1); expect('point-no-attributes', gl, 0, 0, 4, 4, [0, 255, 0, 255]); }
  { const gl = make(50, 50); prog(gl, 'attribute vec2 pos; void main() { gl_Position = vec4(pos, 0.0, 1.0); }', solid);
    gl.uniform4f(gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), 'col'), 0, 0.5, 1, 1);
    buf(gl, [-1, -1, 1, -1, -1, 1, 1, 1]); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); expect('simple', gl, 0, 0, 50, 50, [0, 128, 255, 255], 1);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); buf(gl, [0, 0.9, -0.9, -0.9, 0.9, -0.9]); gl.drawArrays(gl.TRIANGLES, 0, 3);
    expect('triangle centre', gl, 24, 12, 2, 2, [0, 128, 255, 255], 1); expect('triangle corner', gl, 0, 49, 1, 1, [0, 0, 0, 255]); }
  // gl-clear: clears with alpha and premultipliedAlpha variants
  for (const opts of [{}, {alpha: false}, {premultipliedAlpha: false}]) { const gl = make(8, 8, opts);
    gl.clearColor(1, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); expect('gl-clear ' + JSON.stringify(opts), gl, 0, 0, 8, 8, [255, 0, 0, 255]);
    gl.clearColor(0, 1, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); expect('gl-clear ' + JSON.stringify(opts), gl, 0, 0, 8, 8, [0, 255, 0, 255]); }
  // read-pixels-test: reads partly outside the framebuffer leave the outside untouched; inside is the clear colour
  { const gl = make(32, 32); gl.clearColor(0.2, 0.4, 0.6, 0.8); gl.clear(gl.COLOR_BUFFER_BIT); const want = read(gl, 0, 0, 1, 1);
    for (const [x, y, w, h] of [[-5, -5, 10, 10], [27, 27, 10, 10], [-1, 10, 34, 2], [10, -1, 2, 34], [0, 0, 32, 32]]) {
      const p = new Uint8Array(w * h * 4).fill(0x77); gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, p);
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) { const inside = x + i >= 0 && y + j >= 0 && x + i < 32 && y + j < 32;
        const got = Array.from(p.subarray(4 * (j * w + i), 4 * (j * w + i) + 4)), exp = inside ? Array.from(want) : [0x77, 0x77, 0x77, 0x77];
        if (got.join() !== exp.join()) { fails.push(`read-pixels ${[x, y, w, h]}: (${i},${j}) ${got} != ${exp}`); break; } } } }
  // read-pixels-pack-alignment: a colourful buffer read at alignments 1, 2, 4, 8 and odd widths agrees with a full read
  { const gl = make(13, 7); gl.enable(gl.SCISSOR_TEST);
    for (let i = 0; i < 13 * 7; i++) { gl.scissor(i % 13, i / 13 | 0, 1, 1); gl.clearColor((i * 3 % 256) / 255, (i * 7 % 256) / 255, (i * 11 % 256) / 255, 1); gl.clear(gl.COLOR_BUFFER_BIT); }
    gl.disable(gl.SCISSOR_TEST); const full = read(gl, 0, 0, 13, 7);
    for (const align of [1, 2, 4, 8]) for (const [x, y, w, h] of [[0, 0, 13, 7], [1, 2, 5, 3], [3, 1, 7, 5]]) {
      gl.pixelStorei(gl.PACK_ALIGNMENT, align); const stride = Math.ceil(w * 4 / align) * align, p = new Uint8Array(stride * (h - 1) + w * 4);
      gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, p);
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) for (let c = 0; c < 4; c++)
        if (p[j * stride + 4 * i + c] !== full[4 * ((y + j) * 13 + x + i) + c]) { fails.push(`pack-alignment ${align} ${[x, y, w, h]}`); j = h; i = w; break; } }
    gl.pixelStorei(gl.PACK_ALIGNMENT, 4); }
  return fails;
}"""


@pytest.mark.slow
async def test_t17_cts_style_pages_pass_for_50_profiles(port):
    seeds = [hashlib.sha256(f"cts{i}".encode()).hexdigest()[:32] for i in range(50)]
    results = await evaluate(port, CTS, (None, *seeds))
    assert results[0] == [], results[0]
    failed = {seed: r for seed, r in zip(seeds, results[1:], strict=True) if r}
    assert not failed, failed


# getImageData of each image whole, in part and past the edges, its export, and both again after putImageData of the
# whole read (patch 0059's round trip); an OffscreenCanvas too.
READBACK = """async () => { LIB
  const out = {};
  for (const [name, [w, h, draw]] of Object.entries(IMAGES)) {
    const c = canvas(w, h), ctx = c.getContext('2d'); draw(ctx, w, h);
    const whole = ctx.getImageData(0, 0, w, h), png = c.toDataURL();
    const sub = pixels(c, 7, 5, 31, 17), oob = pixels(c, -3, -2, w + 6, h + 5);
    ctx.putImageData(whole, 0, 0);
    out[name] = {w, h, img: b64(whole.data), sub, oob, png, again: pixels(c), png2: c.toDataURL()};
  }
  const o = new OffscreenCanvas(100, 50); fullBleed(o.getContext('2d'), 100, 50);
  out.offscreen = {w: 100, h: 50, img: pixels(o), png: await blobURL(await o.convertToBlob())};
  return out;
}""".replace("LIB", LIB)


def padded(rgba: bytes, w: int, h: int, dx: int, dy: int, pw: int, ph: int) -> bytes:
    """`rgba` at (dx, dy) of a transparent black pw x ph bitmap: a read past the canvas's edges."""
    out = bytearray(4 * pw * ph)
    for y in range(h):
        out[4 * ((dy + y) * pw + dx) : 4 * ((dy + y) * pw + dx + w)] = rgba[4 * y * w : 4 * (y + 1) * w]
    return bytes(out)


@pytest.mark.skipif("profile_noise_readback" not in _features(), reason="build without profile_noise_readback (0059)")
async def test_t22_get_image_data_is_noised_only_with_the_readback_switch(port):
    """Patch 0059, the project's the opt-in: with the seed alone getImageData is exact; with
    --lds-farbling-readback it is what the export carries (the model's 2D rules over the whole canvas), a read of any
    part agrees with the whole, and after putImageData of it a read and an export give the same values again."""
    chromium_or_skip()
    assert chrome_refuses(NATIVE, "--lds-farbling-readback")  # the flag needs the seed
    dev, plain = await evaluate(port, READBACK)
    (noised,) = await evaluate(port, READBACK, (SEED_A,), "--lds-farbling-readback")
    for name, d in dev.items():
        w, h, img = d["w"], d["h"], unb64(d["img"])
        assert plain[name]["img"] == d["img"], name
        want = exported(img, w, h, SEED_A, "2d")
        n = noised[name]
        assert want != img and unb64(n["img"]) == want == decoded(n["png"]), name
        if name == "offscreen":
            continue
        assert unb64(n["sub"]) == crop(want, w, 7, 5, 31, 17), name
        assert unb64(n["oob"]) == padded(want, w, h, 3, 2, w + 6, h + 5), name
        assert unb64(n["again"]) == want == decoded(n["png2"]), name  # nothing noised twice


# The probe's keys by the --lds-noise-surfaces name that covers them (patch 0079)
SURFACE_KEYS = {"canvas": ("c2d", "off2d"), "webgl": ("gl",), "audio": ("audio", "analyser")}


@pytest.mark.skipif("noise_surfaces" not in _features(), reason="build without noise_surfaces (0079)")
async def test_t23_noise_only_on_the_listed_surfaces(port):
    """Patch 0079 (a lab profile's canvas, WebGL readback and offline audio each noise, config or
    host): with --lds-noise-surfaces the listed surfaces carry the profile's noise exactly as without the switch, the
    others the device's own output byte for byte: canvas the 2D exports (and VideoFrame copies of a 2D canvas,
    getImageData with --lds-farbling-readback), webgl WebGL readPixels and exports (and a WebGL canvas's VideoFrame
    copies), audio the offline render and its analyser; none: all exact; all three: patch 0007 as it was. The switch
    needs the seed and takes only those names."""
    chromium_or_skip()
    assert chrome_refuses(NATIVE, "--lds-noise-surfaces=canvas")  # needs the seed
    for bad in ("pixels", "canvas,", "", "Canvas"):
        assert chrome_refuses(NATIVE, f"--lds-farbling-seed={SEED_A}", f"--lds-noise-surfaces={bad}"), bad
    base = without_screenshot(await baseline(port))
    (prof,) = await evaluate(port, PROBE, (SEED_A,))
    check_against_model(prof, SEED_A, base)
    assert set(prof) == {k for keys in SURFACE_KEYS.values() for k in keys}
    for listed in ("canvas", "webgl", "audio", "webgl,audio", "none", "canvas,webgl,audio"):
        (res,) = await evaluate(port, PROBE, (SEED_A,), f"--lds-noise-surfaces={listed}")
        for surface, keys in SURFACE_KEYS.items():
            for key in keys:
                assert res[key] == (prof if surface in listed.split(",") else base)[key], (listed, key)
    if V3:  # VideoFrame(canvas).copyTo: the canvas's own surface decides
        dev, noised = await evaluate(port, COPY_TO, (None, SEED_A))
        (canvas,) = await evaluate(port, COPY_TO, (SEED_A,), "--lds-noise-surfaces=canvas")
        assert canvas["2d"] == noised["2d"] != dev["2d"] and canvas["offscreen"] == noised["offscreen"]
        assert canvas["webgl"] == dev["webgl"] != noised["webgl"]
    if "profile_noise_readback" in _features():  # getImageData is the canvas surface's
        readback = "--lds-farbling-readback"
        (dev,) = await evaluate(port, READBACK, (None,))
        (off,) = await evaluate(port, READBACK, (SEED_A,), readback, "--lds-noise-surfaces=webgl,audio")
        (on,) = await evaluate(port, READBACK, (SEED_A,), readback, "--lds-noise-surfaces=canvas")
        assert off == dev
        for name, d in dev.items():
            assert unb64(on[name]["img"]) == exported(unb64(d["img"]), d["w"], d["h"], SEED_A, "2d"), name


# A WebGL canvas read on every path: readPixels, its PNG, drawn into a 2D canvas (alone and at an offset in a
# transparent surround) and read with getImageData, through createImageBitmap, and that bitmap as a texture read back
# from a framebuffer object (patch 0101)
GL_READS = """async () => { LIB
  const out = {};
  for (const t of ['webgl', 'webgl2']) {
    const c = canvas(64, 64), gl = c.getContext(t, {preserveDrawingBuffer: true}); drawGL(gl);
    const px = new Uint8Array(64 * 64 * 4); gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
    const copy = canvas(64, 64); copy.getContext('2d').drawImage(c, 0, 0);
    const big = canvas(80, 72); big.getContext('2d').drawImage(c, 9, 5);
    const bmp = await createImageBitmap(c), viaBitmap = canvas(64, 64); viaBitmap.getContext('2d').drawImage(bmp, 0, 0);
    const g = canvas(64, 64).getContext('webgl'), tex = g.createTexture(), fb = g.createFramebuffer();
    g.bindTexture(g.TEXTURE_2D, tex); g.texImage2D(g.TEXTURE_2D, 0, g.RGBA, g.RGBA, g.UNSIGNED_BYTE, bmp);
    g.bindFramebuffer(g.FRAMEBUFFER, fb); g.framebufferTexture2D(g.FRAMEBUFFER, g.COLOR_ATTACHMENT0, g.TEXTURE_2D, tex, 0);
    const texPx = new Uint8Array(64 * 64 * 4); g.readPixels(0, 0, 64, 64, g.RGBA, g.UNSIGNED_BYTE, texPx);
    out[t] = {px: b64(px), png: c.toDataURL(), copy: pixels(copy), copyPng: copy.toDataURL(), big: pixels(big, 9, 5, 64, 64),
              bitmap: pixels(viaBitmap), tex: b64(texPx)};
  }
  return out;
}""".replace("LIB", LIB)


@pytest.mark.skipif("noise_readback_webgl" not in _features(), reason="build without noise_readback_webgl (0101)")
async def test_t24_a_webgl_canvas_reads_alike_on_every_path_with_readback(port):
    """Patch 0101 (round 12's lie probe: a WebGL canvas drawn into a 2D canvas and read with getImageData differed from
    readPixels in 57-59 of 4096 pixels with readback on, 0 in stock Chrome): with --lds-farbling-readback a WebGL
    canvas's reads take the 2D rule, so readPixels, its PNG, getImageData of a 2D copy (also at an offset in a
    transparent surround), of a copy through createImageBitmap, and that bitmap as a texture read from a framebuffer
    object are the same pixels (the model's 2D rule over the device's); with the seed alone the WebGL rule stays."""
    chromium_or_skip()
    dev, seed_only = await evaluate(port, GL_READS)
    (rb,) = await evaluate(port, GL_READS, (SEED_A,), "--lds-farbling-readback")
    for t, d in dev.items():
        img = M.flip_rows(unb64(d["px"]), 64, 64)
        assert img == unb64(d["copy"]) == unb64(d["big"]) == unb64(d["bitmap"]) == unb64(d["tex"]), t  # stock: alike
        want = exported(img, 64, 64, SEED_A, "2d")
        r = rb[t]
        assert want != img, t
        assert M.flip_rows(unb64(r["px"]), 64, 64) == decoded(r["png"]) == want, t
        assert unb64(r["copy"]) == decoded(r["copyPng"]) == unb64(r["big"]) == want, t
        assert unb64(r["bitmap"]) == unb64(r["tex"]) == want, t
        s = seed_only[t]  # no readback: readPixels and the PNG keep the WebGL rule, getImageData stays exact
        assert unb64(s["px"]) == R.noise_pixels(unb64(d["px"]), 64, 64, SEED_A, "webgl"), t
        assert unb64(s["copy"]) == img and unb64(s["tex"]) == img, t
