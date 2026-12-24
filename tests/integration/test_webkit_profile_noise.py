"""LDS-patched WebKitGTK, patch 0006: the "profile" noise mode (LDS_NOISE_KEY), the WebKit counterpart of
tests/integration/test_native_profile_noise.py (Chromium patch 0007).

Every export is compared byte for byte with the reference model (tests/support/lds_noise_model.py): a decoded
toDataURL/toBlob/convertToBlob equals model(getImageData of the same canvas), WebGL default-framebuffer readPixels and
WebGL canvas exports equal model(the same call in device mode), and an OfflineAudioContext result equals model(the
same render without a key); the offline inputs of AnalyserNode, ScriptProcessorNode and AudioWorklet carry the same
rule. getImageData, display, playback and compute paths stay exact. Each probe is one launch of the WebKit runner
(lds.runtime.webkit.run, action call_async) on a page of a local HTTP server, at 127.0.0.1 and at localhost: two
sites, both secure contexts. The key is what LDS passes for a profile seed (lds.runtime.webkit.noise_key).

What WebKitGTK lacks here is asserted, not skipped: without patch 0017 WebGL in an OffscreenCanvas (getContext('webgl')
is null in workers, on the main thread and for a transferControlToOffscreen() placeholder, stock included: the
AllowWebGLInWorkers preference is off), so worker and placeholder exports are 2D only; with 0017 (webkit.features() has
"webgl_workers") T3 and T4 also check WebGL in every worker and in placeholders, by the WebGL rule. The SharedArrayBuffer
constructor is absent (shared WebAssembly memory gives one, and readPixels into it is tested). T15 runs under the WebKit CPU quota (lds.platform.cpu_quota:
a cgroup cpu.max where one is delegated to LDS, as lds in systemd-run --scope -p Delegate=yes, docs/DEVELOPMENT.md;
Windows: the runner's job object). Not
ported: T16 (through LDS: test_devicelab_sessions.py), the Khronos checkout pages of T17 (the CTS-style replica runs).
"""

import base64
import hashlib
import json
import statistics
import struct
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lds.platform import cpu_quota
from lds.runtime import webkit
from tests.conftest import is_web_process
from tests.support import lds_noise_model as M

V3 = "profile_noise_v3" in webkit.features()  # native/webkit 0074: the translucent rule
V4 = "profile_noise_v4" in webkit.features()  # native/webkit 0078: the keyed pairs (Chromium 0095)
R = M.Build(webkit.features())  # the model of this prefix's rules

pytestmark = pytest.mark.usefixtures("webkit_engine")  # the patched WebKitGTK: a stock library fails, none skips

SEED_A, SEED_B = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
# LDS_NOISE_KEY values the engine ignores (LDS only ever passes 16 lowercase hex digits)
BAD_KEYS = ("0123456789ABCDEF", "0123", "0123456789abcdef0", "g123456789abcdef", "")
A, B = "127.0.0.1", "localhost"  # two sites of the same server

# Shared by pages, frames and workers. The fingerprinting-style drawings are the Chromium suite's.
LIB = r"""
const b64 = u8 => { let s = ''; for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192)); return btoa(s); };
const blobURL = async blob => 'data:' + blob.type + ';base64,' + b64(new Uint8Array(await blob.arrayBuffer()));
const canvas = (w, h) => { const c = typeof document === 'undefined' ? new OffscreenCanvas(w, h) : document.createElement('canvas');
                           c.width = w; c.height = h; return c; };
const pixels = (c, x = 0, y = 0, w = c.width, h = c.height) => b64(c.getContext('2d').getImageData(x, y, w, h).data);
const toBlob = c => c.convertToBlob ? c.convertToBlob() : new Promise(r => c.toBlob(r));
// a SharedArrayBuffer view of n bytes: WebKitGTK has no SharedArrayBuffer constructor, shared WebAssembly memory has one
const sab = n => { const pages = Math.max(1, Math.ceil(n / 65536));
  return new Uint8Array(new WebAssembly.Memory({initial: pages, maximum: pages, shared: true}).buffer, 0, n); };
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
  if (webgl2) {  // a read buffer of NONE (antialiased: WebKit still reads the resolve target), skip pixels without a row length
    const sub = () => { const p = new Uint8Array(39 * 30 * 4 + 8).fill(0x77); gl.readPixels(10, 20, 39, 30, gl.RGBA, gl.UNSIGNED_BYTE, p); return [b64(p), gl.getError()]; };
    gl.readBuffer(gl.NONE); r.none = sub(); gl.readBuffer(gl.BACK);
    gl.pixelStorei(gl.PACK_SKIP_PIXELS, 1); r.failed = sub(); gl.pixelStorei(gl.PACK_SKIP_PIXELS, 0);
  }
  return r;
}
async function imagesGL() {  // a WebGL canvas (OffscreenCanvas in workers: null without patch 0017)
  const c = canvas(64, 64), gl = c.getContext('webgl', {preserveDrawingBuffer: true});
  if (!gl) return null;
  drawGL(gl);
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
async function probeAll() {  // every readback kind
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
  // AnalyserNode data at a suspend, and the rendered samples it saw (offline: noised input, T10)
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
  // what an offline ScriptProcessorNode's script reads (its events run on the main thread while the render goes on)
  const sc = new OfflineAudioContext(1, 8192, 44100), o3 = sc.createOscillator(), sp = sc.createScriptProcessor(1024, 1, 1);
  o3.type = 'sawtooth'; o3.frequency.value = 777.7; const seen = [];
  sp.onaudioprocess = e => { if (seen.length < 2) seen.push(Array.from(e.inputBuffer.getChannelData(0))); };
  o3.connect(sp); sp.connect(sc.destination); o3.start(0); await sc.startRendering();
  r.scriptProcessor = seen;
  return r;
}
"""

SHOW = """fpText(document.getElementById('shown2d').getContext('2d'));
drawGL(document.getElementById('shownGL').getContext('webgl'));"""
PAGES = {
    "": b"",
    # the canvases a page shows (T8: what is displayed is the device's)
    "show": b"""<canvas id="shown2d" width="120" height="40" style="position:absolute;left:0;top:0"></canvas>
<canvas id="shownGL" width="64" height="64" style="position:absolute;left:120px;top:0"></canvas>
<script src="/lib.js"></script><script>"""
    + SHOW.encode()
    + b"</script>",
    # a frame that runs the probe and posts the result to its parent
    "child": b"<script src=/lib.js></script><script>probeAll().then(r => parent.postMessage(r, '*'))</script>",
}
WORKER_SCRIPTS = {
    "/lib.js": LIB,
    "/worker.js": LIB + "\ncontextImages().then(r => postMessage(r));",
    "/shared.js": LIB + "\nonconnect = async e => e.ports[0].postMessage(await contextImages());",
    "/service.js": LIB + "\nonmessage = async e => e.ports[0].postMessage(await contextImages());",
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if path in WORKER_SCRIPTS:
            body, kind = WORKER_SCRIPTS[path].encode(), "text/javascript"
        else:
            page = PAGES.get(query.split("&")[0] if query != "isolated" else "", b"")
            body, kind = b'<!doctype html><title>lds</title><body style="margin:0;background:#fff">' + page, "text/html"
        self.send_response(200)
        if query == "isolated":  # crossOriginIsolated (finer timers for T14, shared memory for T4)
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


def env_for(seed: str | None) -> dict:
    return {"noise": "profile", "noise_seed": seed} if seed else {}


def launch(
    port: int, fn: str, seed: str | None = None, *, host: str = A, query: str = "", timeout_ms: int = 90000, **kw: Any
) -> Any:
    """`fn` (an async JS function) awaited in one WebKit launch of page `/{query}` on `host` (seed None: device)."""
    body = LIB + f"\nreturn JSON.stringify(await ({fn})());"
    url = f"http://{host}:{port}/{query}"
    out = webkit.run(env_for(seed), url, action="call_async", script=body, timeout_ms=timeout_ms, **kw)
    return json.loads(out["result"])


def evaluate(port: int, fn: str, seeds=(None, SEED_A), **kw: Any) -> list:
    return [launch(port, fn, seed, **kw) for seed in seeds]


def unb64(value: str) -> bytes:
    return base64.b64decode(value)


def decoded(value: str) -> bytes:
    return M.decode_png(value)[2]


PROBE = "probeAll"
_baseline: dict = {}


def baseline(port: int) -> dict:
    """Device mode: no key."""
    if not _baseline:
        _baseline.update(launch(port, PROBE))
    return _baseline


def opaque(rgba: bytes) -> bytes:
    """Non-opaque pixels blanked."""
    return b"".join(rgba[i : i + 4] if rgba[i + 3] == 255 else bytes(4) for i in range(0, len(rgba), 4))


def audio_fixed(samples: list[float], seed: str) -> bool:
    """Every sample is what the audio rule makes of it (the rule is idempotent): what a noised input looks like."""
    return R.noise_audio(samples, seed) == samples


def check_reads(r: dict, name: str) -> None:
    """Sub-rectangle, 1x1, packed and out-of-bounds reads agree with the full read (P5); 0x77 outside stays."""
    w, h, full = r["w"], r["h"], unb64(r["px"])

    def area(x: int, y: int, aw: int, ah: int) -> bytes:
        return b"".join(full[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + aw)] for j in range(ah))

    assert unb64(r["sub"]) == area(10, 20, 39, 30) == unb64(r["unpacked"]), name
    assert unb64(r["one"]) == area(33, 17, 1, 1), name
    assert r["gaps"] > 0 and r["pack"][0] == 8 and r["pack"][2] == 0, (name, r["pack"])
    if "failed" in r:
        # a read buffer of NONE is an error, but an antialiased context still writes the drawing buffer it resolved
        # last: the same pixels
        assert r["none"][1] == 0x0502 and unb64(r["none"][0]) == area(10, 20, 39, 30) + b"\x77" * 8, name
        # skip pixels without a row length: INVALID_OPERATION, the destination untouched
        assert r["failed"][1] == 0x0502 and unb64(r["failed"][0]) == b"\x77" * (39 * 30 * 4 + 8), name
    oob, ow = unb64(r["oob"]), w + 6
    for j in range(h + 5):
        for i in range(ow):
            x, y, px = i - 3, j - 2, oob[4 * (j * ow + i) : 4 * (j * ow + i) + 4]
            assert px == (area(x, y, 1, 1) if 0 <= x < w and 0 <= y < h else b"\x77" * 4), (name, x, y)


def exported(rgba: bytes, w: int, h: int, seed: str, rule: str) -> bytes:
    """What an (unpremultiplied) export of `rgba` contains on this prefix: with profile_noise_v3 (patch 0074) the
    translucent rule too, as LDS Chromium's v3 exports; readPixels keeps the pixel rule only."""
    return R.noise_pixels(rgba, w, h, seed, rule, translucent=V3)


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
        if p[3] != 255 and V3:
            assert i in tcands and p[3] == q[3] and M.premultiply(p) == M.premultiply(q), (name, i)
            assert all(a == b or R.changes(a, b, seed) for a, b in zip(p, q, strict=True)), (name, i)
            continue
        assert p[3] == q[3] == 255 and i in cands, (name, i)
        changed = [c for c in range(4) if p[c] != q[c]]
        assert all(c < 3 and R.changes(p[c], q[c], seed) and cands[i][0] >> c & 1 for c in changed), (name, i)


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
        check_change(decoded(b["png"]), want, w, h, "webgl", name, seed)
    assert res["audio"]["data"] == R.noise_audio(base["audio"]["data"], seed)
    assert res["audio"]["copy"] == res["audio"]["data"]
    assert res["analyser"]["ft"] == res["analyser"]["rendered"] == R.noise_audio(base["analyser"]["rendered"], seed)
    for block in res["scriptProcessor"]:  # the script reads noised input
        assert audio_fixed(block, seed) and sum(struct.pack("<f", v)[0] != 0 for v in block) > 900


# ---- Device mode is the original ---------------------------------------------------------------------------


def test_t1_baseline_is_deterministic(port):
    base = baseline(port)
    assert launch(port, PROBE) == base
    for name, r in base["c2d"].items():  # device exports carry getImageData's pixels (translucent ones too)
        assert decoded(r["png"]) == decoded(r["blob"]) == unb64(r["img"]), name
    for name, r in base["gl"].items():
        assert opaque(unb64(r["px"])) == opaque(M.flip_rows(decoded(r["png"]), r["w"], r["h"])), name
        assert decoded(r["png"]) == unb64(r["ref"]), name
        check_reads(r, name)
    assert base["analyser"]["ft"] == base["analyser"]["rendered"]
    for block in base["scriptProcessor"]:  # device input is the raw signal, not a fixed point of the rule
        assert not audio_fixed(block, SEED_A)


@pytest.mark.parametrize("key", BAD_KEYS)
def test_t1_malformed_key_changes_nothing(port, monkeypatch, key):
    base = baseline(port)
    monkeypatch.setenv("LDS_NOISE_KEY", key)  # inherited by the runner and its web process, as LDS's own value is
    assert launch(port, PROBE, host=B) == base


@pytest.mark.parametrize("seed", [None, SEED_A])
def test_t13_key_reaches_every_web_process_only_in_profile_mode(port, monkeypatch, seed):
    """LDS_NOISE_KEY is in the environment of every WebKitWebProcess of the launch (the page's and a cross-site
    frame's, which WebKitGTK puts in the same process) exactly in profile mode, with the value LDS derives."""
    mark = uuid.uuid4().hex
    monkeypatch.setenv("LDS_TEST_LAUNCH", mark)
    fn = """async () => { const f = document.createElement('iframe'); f.src = 'http://localhost:' + location.port + '/';
      document.body.appendChild(f); await new Promise(r => setTimeout(r, 4000)); return 1; }"""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            launch(port, fn, seed)
        except BaseException as e:  # reported below
            errors.append(e)

    done = threading.Thread(target=run)
    done.start()
    seen: dict[int, str | None] = {}
    import psutil

    while done.is_alive():
        for proc in psutil.process_iter(["name"]):
            try:
                if not is_web_process(proc.info["name"]):  # the Cocoa port's get the parameters as __XPC_ variables
                    continue
                env = proc.environ()
            except psutil.Error:
                continue
            if env.get("LDS_TEST_LAUNCH") == mark:
                seen[proc.pid] = env.get("LDS_NOISE_KEY")
        time.sleep(0.2)
    done.join()
    assert not errors, errors
    assert seen, "no web process of the launch found"
    assert set(seen.values()) == {webkit.noise_key(seed) if seed else None}, seen
    if seed:
        assert webkit.noise_key(seed) == f"{M.profile_key(seed):016x}"  # the K of the reference model


# ---- Profile mode ---------------------------------------------------------------------------------------------

FRAMES = """async () => {
  const own = await probeAll();
  const frame = src => new Promise(res => { const f = document.createElement('iframe');
    addEventListener('message', function h(e) { if (e.source === f.contentWindow) { removeEventListener('message', h); res(e.data); } });
    f.src = src; document.body.appendChild(f); });
  const again = await frame(location.origin + '/?child');  // this page's document loaded again
  const cross = await frame('http://localhost:' + location.port + '/?child');  // a cross-site frame
  return {own, again, cross};
}"""


def screenshot(port: int, seed: str | None) -> bytes:
    out = webkit.run(env_for(seed), f"http://{A}:{port}/?show", action="screenshot", settle_ms=800, timeout_ms=30000)
    return M.decode_png(base64.b64decode(out["png_base64"]))[2]


def test_t2_static_per_profile_across_sites_reloads_and_launches(port):
    base = baseline(port)
    res = launch(port, FRAMES, SEED_A)
    relaunch = launch(port, PROBE, SEED_A, host=B)
    check_against_model(res["own"], SEED_A, base)
    for other in (res["again"], res["cross"], relaunch):
        assert other == res["own"]
    assert screenshot(port, SEED_A) == screenshot(port, None)  # what is displayed is unchanged
    other_seed = launch(port, PROBE, SEED_B)
    check_against_model(other_seed, SEED_B, base)
    for name in ("text", "geom", "full"):
        assert other_seed["c2d"][name]["png"] != res["own"]["c2d"][name]["png"] != base["c2d"][name]["png"], name
    assert other_seed["audio"]["sum"] != res["own"]["audio"]["sum"] != base["audio"]["sum"]


CONTEXTS = """async () => {
  const page = await contextImages();
  const dedicated = await new Promise((res, rej) => {
    const w = new Worker('/worker.js'); w.onmessage = e => res(e.data); w.onerror = e => rej(new Error(e.message)); });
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
}""".replace("LIB_JSON", json.dumps(LIB))


GL_WORKERS = "webgl_workers" in webkit.features()  # native/webkit 0017: WebGL for an OffscreenCanvas in workers


def test_t3_same_values_in_every_context(port):
    """Page, dedicated/shared/service worker and a nested about:blank frame export the same. Workers draw WebGL to an
    OffscreenCanvas with patch 0017 (the same pixels and exports as the page's); without it they have none (null),
    so their exports are 2D OffscreenCanvas ones."""
    dev, res = evaluate(port, CONTEXTS, webgl={"workers": GL_WORKERS})
    page = res["page"]
    for name, r in page["c2d"].items():
        want = exported(unb64(r["img"]), r["w"], r["h"], SEED_A, "2d")
        assert decoded(r["png"]) == want, name
        for ctx in ("dedicated", "shared", "service", "blank"):
            other = res[ctx]["c2d"][name]
            assert other["img"] == r["img"] and decoded(other["blob"]) == want, (ctx, name)
    px = R.noise_pixels(unb64(dev["page"]["gl"]["px"]), 64, 64, SEED_A, "webgl")
    png = exported(decoded(dev["page"]["gl"]["blob"]), 64, 64, SEED_A, "webgl")
    assert png != decoded(dev["page"]["gl"]["blob"])
    workers = ("dedicated", "shared", "service")
    for ctx in ("page", "blank", *(workers if GL_WORKERS else ())):
        gl = res[ctx]["gl"]
        assert unb64(gl["px"]) == px and decoded(gl["blob"]) == png, ctx
    for ctx in () if GL_WORKERS else workers:  # no OffscreenCanvas WebGL without 0017, stock included
        assert dev[ctx]["gl"] is None and res[ctx]["gl"] is None, ctx


PLACEHOLDER = """async () => {
async function placeholderDraw(off, kind) {
  if (kind === 'webgl') { const gl = off.getContext('webgl', {preserveDrawingBuffer: true}); if (!gl) return null; drawGL(gl); }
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
    if (own === null) { out[where + '.' + kind] = null; continue; }
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    await new Promise(r => setTimeout(r, 300));  // the frame reaches the placeholder
    out[where + '.' + kind] = {...own, png: c.toDataURL(), toBlob: await blobURL(await new Promise(r => c.toBlob(r)))};
  }
  return out;
}""".replace("LIB_SRC", json.dumps(LIB))


def test_t4_placeholder_exports_like_its_offscreen_canvas(port):
    """P5 for transferControlToOffscreen(): the placeholder's toDataURL/toBlob use the rule of the OffscreenCanvas's
    context (WebGL or 2D, patch 0017 for WebGL), on the main thread and in a worker, so they equal its convertToBlob.
    Without 0017 WebKitGTK offers an OffscreenCanvas no WebGL (asserted, stock included: the AllowWebGLInWorkers
    preference is off), so a placeholder is 2D only."""
    dev, res = evaluate(port, PLACEHOLDER, webgl={"workers": GL_WORKERS})
    for case in () if GL_WORKERS else ("page.webgl", "worker.webgl"):
        assert dev.pop(case) is None and res.pop(case) is None, case
    assert sorted(res) == sorted(["page.2d", "worker.2d", *(["page.webgl", "worker.webgl"] if GL_WORKERS else [])])
    for case, r in res.items():
        device = decoded(dev[case]["png"])
        assert decoded(dev[case]["blob"]) == device and decoded(dev[case]["toBlob"]) == device, case
        want = exported(device, 64, 64, SEED_A, "webgl" if case.endswith("webgl") else "2d")
        assert want != device, case
        assert decoded(r["blob"]) == want and decoded(r["png"]) == want and decoded(r["toBlob"]) == want, case


SHARED = """async () => {
function gradientGL(gl) {  // a full-canvas colour gradient: many WebGL candidates
  program(gl, VS, FS); attrib(gl, 0, [-1, -1, 1, -1, -1, 1, 1, 1], 2); attrib(gl, 1, [1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1, 1], 3);
  gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
}
  if (!crossOriginIsolated) return null;
  const out = {ctor: typeof SharedArrayBuffer}, W = 256, H = 256;
  for (const t of ['webgl', 'webgl2']) {
    const c = canvas(W, H), gl = c.getContext(t, {preserveDrawingBuffer: true, antialias: false}); drawGL(gl);
    const packs = t === 'webgl2' ? [[4, 0, 0, 0], [8, 45, 3, 2]] : [[4, 0, 0, 0], [8, 0, 0, 0]];
    for (const [name, [x, y, w, h]] of [['whole', [0, 0, W, H]], ['sub', [10, 20, 39, 30]], ['oob', [-3, -2, W + 6, H + 5]]])
      for (const [align, len, skipPx, skipRows] of packs) {
        if (len && len < w) continue;
        gl.pixelStorei(gl.PACK_ALIGNMENT, align);
        if (t === 'webgl2') { gl.pixelStorei(gl.PACK_ROW_LENGTH, len); gl.pixelStorei(gl.PACK_SKIP_PIXELS, skipPx); gl.pixelStorei(gl.PACK_SKIP_ROWS, skipRows); }
        const size = Math.ceil((len || w) * 4 / align) * align * (h + skipRows) + 64;
        const plain = new Uint8Array(size).fill(0x77), shared = sab(size).fill(0x77);
        gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, plain); gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, shared);
        out[[t, name, align, len].join('.')] = [b64(plain), b64(shared.slice()), gl.getError()];
      }
    gl.pixelStorei(gl.PACK_ALIGNMENT, 4);
    if (t === 'webgl2') { gl.pixelStorei(gl.PACK_ROW_LENGTH, 0); gl.pixelStorei(gl.PACK_SKIP_PIXELS, 0); gl.pixelStorei(gl.PACK_SKIP_ROWS, 0); }
  }
  // A worker scans the memory while the page reads into it again and again: it may only ever see the final values.
  const c = canvas(512, 512), gl = c.getContext('webgl', {preserveDrawingBuffer: true, antialias: false}); gradientGL(gl);
  const scan = `onmessage = e => { const {mem, n, ref} = e.data, v = new Uint8Array(mem.buffer, 0, n), ctl = new Int32Array(mem.buffer, n, 2);
    let seen = 0, scans = 0; Atomics.store(ctl, 1, 1);
    while (Atomics.load(ctl, 0) === 0) { for (let i = 0; i < ref.length; i++) if (v[i] !== ref[i]) seen++; scans++; }
    postMessage({seen, scans}); };`;
  out.race = {};
  for (const [name, [x, y, w, h]] of [['whole', [0, 0, 512, 512]], ['sub', [1, 1, 510, 510]]]) {
    const n = w * h * 4, pages = Math.ceil((n + 8) / 65536), mem = new WebAssembly.Memory({initial: pages, maximum: pages, shared: true});
    const view = new Uint8Array(mem.buffer, 0, n), ctl = new Int32Array(mem.buffer, n, 2);
    gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, view);
    const ref = view.slice();
    const worker = new Worker(URL.createObjectURL(new Blob([scan], {type: 'text/javascript'})));
    const done = new Promise(r => worker.onmessage = e => r(e.data));
    try { worker.postMessage({mem, n, ref}); } catch (e) { out.race[name] = e.name; worker.terminate(); continue; }
    while (Atomics.load(ctl, 1) === 0) await new Promise(r => setTimeout(r, 1));
    for (let i = 0; i < 300; i++) gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, view);
    Atomics.store(ctl, 0, 1);
    out.race[name] = {...await done, final: view.every((v, i) => v === ref[i])};
    worker.terminate();
  }
  return out;
}"""


def test_t4_shared_array_buffer_reads_never_show_device_values(port):
    """readPixels into a SharedArrayBuffer view (shared WebAssembly memory: WebKitGTK has no SharedArrayBuffer
    constructor) returns what an ArrayBuffer read returns. The Chromium suite's race runs too: WebKitGTK 2.54 posts
    shared memory to a worker of a crossOriginIsolated page (2.52 threw DataCloneError), and the worker, scanning the
    memory while the page reads into it again and again, never sees anything but the final values."""
    for res in evaluate(port, SHARED, query="?isolated"):
        assert res is not None, "page not crossOriginIsolated"
        # the Cocoa port has the constructor in a crossOriginIsolated page, as Safari; WebKitGTK has none
        assert res.pop("ctor") == ("function" if webkit.MAC else "undefined")
        race = res.pop("race")
        for name in ("whole", "sub"):
            r = race[name]
            assert isinstance(r, dict) and r["seen"] == 0 and r["scans"] > 0 and r["final"], (name, r)
        for name, (plain, shared, error) in res.items():
            assert error == 0 and shared == plain, name


LARGE = """async () => {
  // 1100x1100 noisy pixels: a read of part of it is more than the 4 MiB the thread keeps, so it goes in 2 strips
  const W = 1100, H = 1100, gl = canvas(W, H).getContext('webgl2', {preserveDrawingBuffer: true, antialias: false});
  program(gl, VS, 'precision highp float; void main() { vec2 p = gl_FragCoord.xy; gl_FragColor = vec4(fract(sin(dot(p, ' +
    'vec2(12.9898, 78.233))) * 43758.5453), fract(p.x * 0.37), fract(p.y * 0.53), 1.0); }');
  attrib(gl, 0, [-1, -1, 1, -1, -1, 1, 1, 1], 2); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  const whole = new Uint8Array(W * H * 4); gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, whole);
  const out = {whole: b64(new Uint8Array(await crypto.subtle.digest('SHA-256', whole))), bad: {}};
  for (const [x, y, w, h] of [[1, 1, W - 2, H - 2], [0, 0, W - 1, H], [0, 0, W, H], [5, 948, 300, 7], [-2, -3, W + 4, H + 6]])
    for (const shared of [false, true]) {
      const n = w * h * 4, view = (shared ? sab(n) : new Uint8Array(n)).fill(0x77);
      gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, view);
      let bad = gl.getError();
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) for (let k = 0; k < 4; k++) {
        const gx = x + i, gy = y + j, inside = gx >= 0 && gy >= 0 && gx < W && gy < H;
        bad += view[4 * (j * w + i) + k] !== (inside ? whole[4 * (gy * W + gx) + k] : 0x77);
      }
      out.bad[[x, y, w, h, shared]] = bad;
    }
  return out;
}"""


def test_t4_reads_larger_than_the_kept_buffer_equal_the_whole_read(port):
    """A read of part of a drawing buffer larger than the 4 MiB the thread keeps (read in strips), into an
    ArrayBuffer or shared memory, equals those pixels of a read of the whole; bytes outside it stay."""
    dev, prof = evaluate(port, LARGE, query="?isolated")
    for res in (dev, prof):
        assert len(res["bad"]) == 10 and not any(res["bad"].values()), res["bad"]
    assert prof["whole"] != dev["whole"]


CHUNKED = """async () => {
  // 640x480 is past 0081's 2 x 2^17 pixels: the rule runs in chunks of rows on helper threads, here across bands of
  // gradient (every pixel gated), flat, hashed and translucent pixels
  const W = 640, H = 480, gl = canvas(W, H).getContext('webgl2', {preserveDrawingBuffer: true, antialias: false});
  program(gl, VS, 'precision highp float; void main() { vec2 p = gl_FragCoord.xy; float b = mod(floor(p.y / 37.0) + ' +
    'floor(p.x / 101.0), 4.0); gl_FragColor = b < 0.5 ? vec4(fract(p.x * 7.0 / 256.0), fract(p.y * 3.0 / 256.0), ' +
    'fract((p.x + p.y * p.y) / 256.0), 1.0) : b < 1.5 ? vec4(0.35, 0.55, 0.12, 1.0) : b < 2.5 ? vec4(fract(sin(dot(p, ' +
    'vec2(12.9898, 78.233))) * 43758.5453), fract(p.x * 0.37), fract(p.y * 0.53), 1.0) : vec4(0.24, 0.12, 0.08, 0.5); }');
  attrib(gl, 0, [-1, -1, 1, -1, -1, 1, 1, 1], 2); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  const px = new Uint8Array(W * H * 4), part = new Uint8Array((W - 2) * (H - 2) * 4);
  gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, px); gl.readPixels(1, 1, W - 2, H - 2, gl.RGBA, gl.UNSIGNED_BYTE, part);
  let bad = 0;  // the part's chunks start at other rows than the whole's
  for (let j = 0; j < H - 2; j++) for (let i = 0; i < 4 * (W - 2); i++) bad += part[4 * (W - 2) * j + i] !== px[4 * W * (j + 1) + 4 + i];
  const c2 = canvas(W, H), ctx = c2.getContext('2d'); ctx.drawImage(gl.canvas, 0, 0);
  return {px: b64(px), bad, img: b64(ctx.getImageData(0, 0, W, H).data), png: c2.toDataURL()};
}"""


def test_t4_rects_in_chunks_of_rows_are_the_model(port):
    """Patch 0081 (noise_parallel_rows): a WebGL read and a 2D export past 2 x 2^17 pixels, which the engine splits into
    chunks of rows on helper threads, are byte for byte the model's one pass; a part read agrees with the whole."""
    w, h = 640, 480
    dev, prof = evaluate(port, CHUNKED)
    assert dev["bad"] == prof["bad"] == 0
    assert unb64(prof["px"]) == R.noise_pixels(unb64(dev["px"]), w, h, SEED_A, "webgl") != unb64(dev["px"])
    assert decoded(prof["png"]) == exported(unb64(prof["img"]), w, h, SEED_A, "2d") != unb64(prof["img"])


COPIES = """async () => {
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
}"""


def crop(rgba: bytes, w: int, x: int, y: int, cw: int, ch: int) -> bytes:
    return b"".join(rgba[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + cw)] for j in range(ch))


def mirror(rgba: bytes, w: int, h: int) -> bytes:
    return b"".join(rgba[4 * (y * w + x) : 4 * (y * w + x) + 4] for y in range(h) for x in reversed(range(w)))


def test_t4_copies_and_mirrors_export_like_the_source(port):
    (res,) = evaluate(port, COPIES, (SEED_A,))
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


IDEMPOTENT = """async () => {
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
}"""


def test_t5_exports_and_audio_are_idempotent(port):
    dev, prof = evaluate(port, IDEMPOTENT)
    for res in (dev, prof):  # export -> img -> export: the opaque pixels (all the rule reads) come back, then stay
        first, drawn = decoded(res["png"]), unb64(res["drawn"])
        assert opaque(drawn) == opaque(first)
        if V3 and res is prof:
            # the translucent rule keeps premultiplied values: the redraw exports as the model of what was drawn. On
            # Cocoa that is the same export, the translucent pixels drawn back being the device's (as Chromium's T5);
            # WebKitGTK and the Windows port store the decoded image premultiplied, rounded (their device mode too)
            w, h, _ = M.decode_png(res["png"])
            assert decoded(res["again"]) == exported(drawn, w, h, SEED_A, "2d")
            if webkit.MAC:
                assert decoded(res["again"]) == first
                img = unb64(res["img"])
                assert drawn == b"".join(first[i : i + 4] if first[i + 3] == 255 else img[i : i + 4]
                                         for i in range(0, len(first), 4))  # fmt: skip
            continue
        assert decoded(res["again"]) == drawn
        # WebKitGTK stores the decoded image premultiplied: translucent pixels come back rounded, in device mode too;
        # the Cocoa port's CoreGraphics draws them back exactly, as Safari
        assert (drawn == first) if webkit.MAC else (drawn != first)
    for res in (dev, prof):
        assert res["cycles"]  # 50 getImageData/putImageData cycles change nothing
        assert res["rerender"] == res["fp"]  # rendering the result again gives the result
        assert res["worklet"] == res["fp"]  # through a pass-through worklet: the same render
    # the worklet's script reads the noised samples, the same the render gives (device: the raw ones)
    assert prof["tap"][:4992] == prof["fp"][:4992] and audio_fixed(prof["tap"], SEED_A)
    assert dev["tap"][:4992] == dev["fp"][:4992] and not audio_fixed(dev["tap"], SEED_A)


TRANSLUCENT_GL = """async () => {  // every pixel its own colour and alpha (1..254), premultiplied where the context is
  const out = {};
  for (const t of ['webgl', 'webgl2']) for (const premultipliedAlpha of [true, false]) {
    const c = canvas(64, 64), gl = c.getContext(t, {preserveDrawingBuffer: true, premultipliedAlpha, antialias: false});
    program(gl, VS, 'precision highp float; uniform float pm; void main() { vec2 p = floor(gl_FragCoord.xy); ' +
      'float a = (1.0 + mod(p.x * 7.0 + p.y * 13.0, 254.0)) / 255.0; vec3 c = vec3(p.x / 63.0, p.y / 63.0, ' +
      'fract(p.x * p.y / 17.0)); gl_FragColor = vec4(mix(c, c * a, pm), a); }');
    gl.uniform1f(gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), 'pm'), premultipliedAlpha ? 1 : 0);
    attrib(gl, 0, [-1, -1, 3, -1, -1, 3], 2); attrib(gl, 1, [0, 0, 0, 0, 0, 0, 0, 0, 0], 3);
    gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES, 0, 3);
    out[t + (premultipliedAlpha ? '' : '.straight')] = {png: c.toDataURL(), blob: await blobURL(await toBlob(c))};
  }
  return out;
}"""


@pytest.mark.skipif("noise_webgl_export" not in webkit.features(), reason="WebKit without 0074's noise_webgl_export")
def test_t3_translucent_webgl_exports_are_the_device_export_with_the_rules(port):
    """a WebGL canvas with translucent pixels, premultipliedAlpha true and false, exports what the device's
    own export of it holds with the rules (translucent ones too), as LDS Chromium: on CG a context without
    premultipliedAlpha its drawing buffer's exact values, on Skia the premultiplied buffer as Skia's encoders
    unpremultiply it; only bit 0 changes (v4: within the keyed pair), premultiplied values kept (P7)."""
    dev, prof = evaluate(port, TRANSLUCENT_GL)
    for name, d in dev.items():
        w, h, before = *M.decode_png(d["png"])[:2], decoded(d["png"])
        assert any(0 < before[i + 3] < 255 for i in range(0, len(before), 4)), name  # the scene is translucent
        want = exported(before, w, h, SEED_A, "webgl")
        assert decoded(prof[name]["png"]) == decoded(prof[name]["blob"]) == want, name
        check_change(before, want, w, h, "webgl", name, SEED_A)


def test_t6_change_is_bounded(port):
    """P7 is checked by check_against_model; here the share of changed opaque pixels stays small (with
    profile_noise_v3 translucent ones keep their premultiplied value: check_against_model)."""
    base = baseline(port)
    res = launch(port, PROBE, SEED_A)
    check_against_model(res, SEED_A, base)
    for name, r in res["c2d"].items():
        img, out = unb64(r["img"]), decoded(r["png"])
        changed = sum(img[i + 3] == 255 and img[i : i + 4] != out[i : i + 4] for i in range(0, len(img), 4))
        n_opaque = sum(img[i + 3] == 255 for i in range(0, len(img), 4))
        assert changed <= n_opaque / 32 + 30, (name, changed, n_opaque)


KNOWN_ANSWERS = """async () => {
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
}"""


def test_t7_known_answers_data_and_invariants_stay_exact(port):
    dev, prof = evaluate(port, KNOWN_ANSWERS)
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


def test_t8_realtime_audio_is_exact(port):
    """Realtime contexts (playback, recording, live analysers) are not changed by default: a constant 0.3 stays
    fround(0.3). With LDS_NOISE_SURFACES audio_realtime (0077) the inputs a page reads there (the AudioWorklet's,
    the AnalyserNode's) get the audio rule, keyed by the seed: no longer the constant, the same at every run."""
    (res,) = evaluate(port, T8_REALTIME, (SEED_A,))
    assert res["worklet"] is not None, "no realtime audio rendering on this host"
    assert set(res["worklet"]) == {res["expected"]}, res["worklet"][:4]
    assert set(res["analyser"]) <= {res["expected"], 0}, res["analyser"]
    if "noise_audio_realtime" not in webkit.features():
        return
    runs = [launch_env(port, T8_REALTIME, {**env_for(SEED_A), "noise_surfaces": ["audio", "audio_realtime"]})
            for _ in range(2)]  # fmt: skip
    for noised in runs:
        # the rule is keyed by the value (f(f(x)) = f(x)): a constant input becomes one other value
        assert set(noised["worklet"]) != {noised["expected"]}
        assert all(abs(v - noised["expected"]) < 1e-4 for v in noised["worklet"]), noised["worklet"][:4]
        assert set(noised["analyser"]) - {0} != {noised["expected"]}, noised["analyser"][:4]
    assert sorted(set(runs[0]["worklet"])) == sorted(set(runs[1]["worklet"]))  # the profile's, run after run


# ---- Compute and audio rules --------------------------------------------------------------------------------

COMPUTE = """async () => {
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


def test_t9_compute_paths_stay_exact(port):
    dev, prof = evaluate(port, COMPUTE)
    for res in (dev, prof):
        assert res["fboExact"] and res["floatExact"] and res["intExact"] and res["trapExact"], res
    for key in ("pbo", "texCanvas", "decoded"):
        assert prof[key] == dev[key], key
    assert dev["none"] == prof["none"] == [True, 0x0502]
    assert len(set(dev["decoded"])) > 1000


def test_t10_audio_rules(port):
    base = baseline(port)
    res = launch(port, PROBE, SEED_A)
    data, dev = res["audio"]["data"], base["audio"]["data"]
    assert data == res["audio"]["copy"] == R.noise_audio(dev, SEED_A)
    assert all(abs(v) <= 1 for v in data) and len(set(data)) <= len(set(dev))
    assert all(v == d or abs(v - d) < abs(d) * 2**-15 for v, d in zip(data, dev, strict=True))
    an = res["analyser"]
    assert an["ft"] == an["rendered"] == R.noise_audio(base["analyser"]["rendered"], SEED_A)  # from noised input

    def byte(v: float) -> int:  # RealtimeAnalyser: 128 * (v + 1) in float, clamped, truncated
        s = 128 * struct.unpack("<f", struct.pack("<f", v + 1))[0]
        return int(min(255, max(0, s)))

    assert an["bt"] == [byte(v) for v in an["ft"]]
    assert an["ff"] != base["analyser"]["ff"] and len(an["ff"]) == 512
    assert len(res["scriptProcessor"]) == 2 and all(audio_fixed(b, SEED_A) for b in res["scriptProcessor"])


# ---- Distinct per profile, and limitation L1 ---------------------------------------------------------------------

FP = """async () => {
  const r = {};
  for (const name of ['text', 'geom']) { const [w, h, draw] = IMAGES[name], c = canvas(w, h); draw(c.getContext('2d'), w, h);
    r[name] = {png: c.toDataURL(), img: pixels(c), w, h}; }
  const gc = canvas(64, 64), gl = gc.getContext('webgl', {preserveDrawingBuffer: true}); loopGL(gl);
  const px = new Uint8Array(64 * 64 * 4); gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
  r.gl = {png: gc.toDataURL(), px: b64(px), ref: glRef(gc)};
  const a = await offlineRender(); r.audio = a.sum; r.audioData = a.data;
  // nearest-neighbour x2 upscale of the text image, then exported (L1)
  const [w, h] = IMAGES.text, src = canvas(w, h); fpText(src.getContext('2d'));
  const up = canvas(2 * w, 2 * h), ux = up.getContext('2d'); ux.imageSmoothingEnabled = false; ux.drawImage(src, 0, 0, 2 * w, 2 * h);
  r.upscaled = [pixels(up), up.toDataURL()];
  return r;
}"""


def mask_audio(samples: list[float]) -> list[int]:
    """Float32 bits with the low 8 mantissa bits cleared (L1 for audio)."""
    return [struct.unpack("<I", struct.pack("<f", v))[0] & ~0xFF for v in samples]


def test_t11_profiles_differ_and_l1_is_recorded(port):
    seeds = [hashlib.sha256(str(i).encode()).hexdigest()[:32] for i in range(8)]
    dev, *res = evaluate(port, FP, (None, *seeds))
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
        # 0078's keyed pairs it does not
        same = not V4
        assert (M.mask_lsb(decoded(r["text"]["png"]) + decoded(r["geom"]["png"])) ==
                M.mask_lsb(decoded(dev["text"]["png"]) + decoded(dev["geom"]["png"]))) is same  # fmt: skip
        assert (M.mask_lsb(unb64(r["gl"]["px"])) == M.mask_lsb(unb64(dev["gl"]["px"]))) is same
        # translucent pixels aside: on WebKitGTK the v3 export encodes the model's straight values (as getImageData
        # reads them), the stock encoder unpremultiplies with its own rounding (152 for 153 at alpha 102)
        assert opaque(decoded(r["upscaled"][1])) == opaque(decoded(dev["upscaled"][1]))
        assert r["upscaled"][0] == dev["upscaled"][0]
        assert opaque(decoded(r["upscaled"][1])) == opaque(unb64(r["upscaled"][0]))  # translucent: encoder rounding
        assert (mask_audio(r["audioData"]) == mask_audio(dev["audioData"])) is same
        assert r["audioData"] != dev["audioData"]
    text, geom = (unb64(dev[n]["img"]) for n in ("text", "geom"))
    pairs = R.pairs(SEED_A)  # v4's candidates are a seed's
    tc, gc = M.candidates(text, 240, 60, "2d", pairs=pairs), M.candidates(geom, 122, 110, "2d", pairs=pairs)
    print(f"T11: {len(tc)} text and {len(gc)} geometry candidates on WebKitGTK")


def test_t15_the_cpu_quota_is_independent_of_the_noise(port):
    """T15 on WebKit: CPU throttling is an OS quota on the engine's processes (lds.platform.cpu_quota: a cgroup
    cpu.max where systemd delegates one to LDS, the runner's job object on Windows), not Chromium's DevTools rate;
    under it every noised output is the same."""
    ok, where = cpu_quota.status()
    if not ok:
        pytest.skip(f"{where}: run as lds in systemd-run --scope -p User=lds -p Delegate=yes (docs/DEVELOPMENT.md)")
    plain = launch(port, FP, SEED_A)
    with cpu_quota.cpu_quota(3) as cg:
        assert launch(port, FP, SEED_A, cgroup=cg, timeout_ms=300000) == plain


# ---- Nothing visible to scripts ---------------------------------------------------------------------------------

NATIVE_CHECK = """async () => {
  const fns = [HTMLCanvasElement.prototype.toDataURL, HTMLCanvasElement.prototype.toBlob, OffscreenCanvas.prototype.convertToBlob,
               WebGLRenderingContext.prototype.readPixels, WebGL2RenderingContext.prototype.readPixels,
               CanvasRenderingContext2D.prototype.getImageData, AudioBuffer.prototype.getChannelData,
               OfflineAudioContext.prototype.startRendering, AnalyserNode.prototype.getFloatTimeDomainData];
  const cyclic = f => { try { Object.setPrototypeOf(f, f); return 'no error'; } catch (e) { return e.constructor.name + ': ' + e.message; } };
  return fns.map(f => [Function.prototype.toString.call(f), cyclic(f)]);
}"""


def test_t12_nothing_visible_to_scripts(port):
    dev, prof = evaluate(port, NATIVE_CHECK)
    assert prof == dev
    for source, cyclic in prof:
        assert source.endswith("{\n    [native code]\n}") and cyclic == "TypeError: cyclic __proto__ value", (
            source,
            cyclic,
        )


# ---- Performance --------------------------------------------------------------------------------------------------

PERF = """async () => {
  const out = {};
  for (const kind of ['text', 'dem']) {
  const size = SIZE, c = document.createElement('canvas'); c.width = c.height = size; const x = c.getContext('2d');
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
  const t = {toDataURL: [], toBlobSync: [], toBlob: [], convertToBlobSync: [], convertToBlob: [], readPixels: [], readPixelsPart: []};
  for (let k = 0; k < ROUNDS; k++) {
    let s = performance.now(); c.toDataURL(); t.toDataURL.push(performance.now() - s);
    let done; const p = new Promise(r => { done = r; });
    s = performance.now(); c.toBlob(done); t.toBlobSync.push(performance.now() - s); await p; t.toBlob.push(performance.now() - s);
    s = performance.now(); const q = off.convertToBlob(); t.convertToBlobSync.push(performance.now() - s); await q; t.convertToBlob.push(performance.now() - s);
  }
  for (let k = 0; k < READS; k++) {  // readPixels: medians of 15 or more at every size, however few export rounds
    let s = performance.now(); gl.readPixels(0, 0, size, size, gl.RGBA, gl.UNSIGNED_BYTE, px); t.readPixels.push(performance.now() - s);
    // a read of part of the buffer reads 1 pixel more on every side in profile mode
    s = performance.now(); gl.readPixels(1, 1, size - 2, size - 2, gl.RGBA, gl.UNSIGNED_BYTE, px); t.readPixelsPart.push(performance.now() - s);
  }
  out[kind] = t;
  }
  return out;
}"""

PERF_AUDIO = """async () => {
  const blocks = [];
  for (let b = 0; b < BLOCKS; b++) {
    const t = [];
    for (let k = 0; k < 15; k++) {
      const s = performance.now(), ctx = new OfflineAudioContext(2, 48000, 48000), o = ctx.createOscillator(), n = ctx.createDynamicsCompressor();
      o.type = 'sawtooth'; o.connect(n); n.connect(ctx.destination); o.start();
      const buf = await ctx.startRendering(); buf.getChannelData(0); buf.getChannelData(1); t.push(performance.now() - s);
    }
    blocks.push(t);
  }
  return blocks;
}"""

TIMER = """async () => { let step = Infinity, last = performance.now();
  for (let i = 0; i < 1e6; i++) { const now = performance.now(); if (now > last) { step = Math.min(step, now - last); last = now; } }
  return step; }"""
AUDIO_ROUNDS, AUDIO_BLOCKS = 8, 8
READ_PAIRS, READS = {1000: 8, 4096: 3}, 31  # readPixels-only launches: device/profile pairs by size, reads per op
SYNC_LIMIT = 1.2  # synchronous toBlob/convertToBlob on WebKit


@pytest.mark.slow
@pytest.mark.timing
def test_t14_performance(port):
    """The speed criteria; every value but readPixels' is a median of the rounds, on a
    crossOriginIsolated page (WebKit's timer is 1 ms elsewhere, 20 µs there).

    - readPixels of the default framebuffer adds at most 2 ns per pixel read, on a CPU with AVX-512 (F, BW, DQ, VL);
      the ratios are printed next to it (targets: whole buffer x2.0, part x2.5). Without AVX-512 it is only printed.
    - toDataURL: at most x2.0.
    - toBlob/convertToBlob: the call to its callback/promise at most x2.0, as toDataURL; the synchronous part at most
      x1.2 (Chromium x1.1). WebKitGTK encodes them synchronously, so the rule runs inside
      the call and the synchronous part is the whole encode; on Chromium it excludes the asynchronous encode.
    Exports are medians of 15 rounds at 1000² and of 7 at 4096² (3 of the dem content, whose encode takes 14 s there
    and varies by 1 %).
    - A 1 s stereo 48 kHz offline render plus read: at most x1.05.
    Canvas rows: device and profile launches alternate (two of each) and the lower median of each counts. readPixels
    is the fastest read of each mode instead, over those launches and READ_PAIRS more pairs that only read (READS reads
    per op, which of each pair goes first alternates). The bound is on what the noise adds, about 1.5 ms at 1000² where
    one launch's reads drift by more than that against another's on a shared host (medians of 8 to 16 ms for the same
    device read): resampled from 19 pairs of launches of one engine, the lowest of 5 medians broke the bound on some
    row 7 times in 10, the fastest read of 10 launches 1 time in 50, and both saw an added 1 ns per pixel. Audio:
    AUDIO_ROUNDS rounds of a device and a profile launch next to each other (which one goes first alternates), each
    rendering AUDIO_BLOCKS blocks of 15; every profile block's median is divided by the same block's median in the
    device launch of its round, and the median of these ratios counts.
    """
    med: dict[tuple, list[float]] = {}
    timers, audio = [], []
    for seed in (None, SEED_A, None, SEED_A):
        timers.append(launch(port, TIMER, seed, query="?isolated"))
        for size, rounds in ((1000, 15), (4096, 7)):
            fn = PERF.replace("SIZE", str(size)).replace("READS", "15")
            fn = fn.replace("ROUNDS", f"(kind === 'dem' && size > 4000 ? 3 : {rounds})")
            for kind, ops in launch(port, fn, seed, query="?isolated", timeout_ms=600000).items():
                for op, values in ops.items():
                    of = min if op.startswith("readPixels") else statistics.median
                    med.setdefault((seed, size, kind, op), []).append(of(values))
    for size, pairs in READ_PAIRS.items():
        for r in range(pairs):
            for seed in (SEED_A, None) if r % 2 == 0 else (None, SEED_A):
                fn = PERF.replace("SIZE", str(size)).replace("READS", str(READS)).replace("ROUNDS", "0")
                for kind, ops in launch(port, fn, seed, query="?isolated", timeout_ms=600000).items():
                    for op, values in ops.items():
                        if values:  # no exports in these launches
                            med[(seed, size, kind, op)].append(min(values))
    for r in range(AUDIO_ROUNDS):
        blocks = {}
        for seed in (None, SEED_A) if r % 2 == 0 else (SEED_A, None):
            fn = PERF_AUDIO.replace("BLOCKS", str(AUDIO_BLOCKS))
            blocks[seed] = [statistics.median(b) for b in launch(port, fn, seed, query="?isolated", timeout_ms=300000)]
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
        elif op.endswith("Sync"):  # x1.2 on WebKit, whose synchronous part is the encode
            line += " (limit x1.2: the whole encode on WebKitGTK; Chromium x1.1)"
            bad = ratio > SYNC_LIMIT and value - dev > timer + 1e-9
        else:
            line += " (limit x2.0)"
            bad = ratio > 2.0 and value - dev > timer + 1e-9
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
    print(f"T14 (timer {timer:.3f} ms, AVX-512 {gated}):\n" + "\n".join(report))
    assert not failures, failures


def _avx512() -> bool:
    """The CPU has what the pixel loops' AVX-512 variant uses (F, BW, DQ, VL); the readPixels bound is gated on it."""
    try:
        flags = next(line for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("flags"))
    except (OSError, StopIteration):
        return False
    return {"avx512f", "avx512bw", "avx512dq", "avx512vl"} <= set(flags.split())


# ---- CTS-style pages (replicas of the Khronos conformance pages named in the spec) -----------------------------

CTS = """async () => {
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
  { const gl = make(2, 2); prog(gl, 'attribute vec2 pos; uniform float size; void main() { gl_PointSize = size; gl_Position = vec4(pos, 0.0, 1.0); }', solid);
    const range = gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE), loc = n => gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), n);
    gl.uniform4f(loc('col'), 1, 0, 0, 1); buf(gl, [0.4, 0.4]);
    for (const size of [1, 2]) { if (size > range[1]) continue; gl.clear(gl.COLOR_BUFFER_BIT);
      gl.uniform1f(loc('size'), size); gl.drawArrays(gl.POINTS, 0, 1);
      for (let y = 0; y < 2; y++) for (let x = 0; x < 2; x++) expect('point-size ' + size, gl, x, y, 1, 1, size === 2 || (x === 1 && y === 1) ? [255, 0, 0] : [0, 0, 0]); } }
  { const gl = make(16, 16); prog(gl, 'attribute vec2 pos; void main() { gl_Position = vec4(pos, 0.0, 1.0); }', solid);
    gl.uniform4f(gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), 'col'), 0, 1, 0, 1);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); buf(gl, [0, 0, -1, -1, 1, -1, 1, 1, -1, 1, -1, -1]); gl.drawArrays(gl.TRIANGLE_FAN, 0, 6);
    expect('tri-fan', gl, 0, 0, 16, 16, [0, 255, 0, 255]);
    gl.clear(gl.COLOR_BUFFER_BIT); buf(gl, [-0.5, -0.5, 0.5, -0.5, 0.5, 0.5, -0.5, 0.5]); gl.drawArrays(gl.LINE_LOOP, 0, 4);
    expect('line-loop inside', gl, 6, 6, 4, 4, [0, 0, 0, 255]); expect('line-loop outside', gl, 0, 0, 2, 2, [0, 0, 0, 255]); }
  { const gl = make(4, 4); prog(gl, 'void main() { gl_PointSize = 4.0; gl_Position = vec4(0.0, 0.0, 0.0, 1.0); }', 'void main() { gl_FragColor = vec4(0.0, 1.0, 0.0, 1.0); }');
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.POINTS, 0, 1); expect('point-no-attributes', gl, 0, 0, 4, 4, [0, 255, 0, 255]); }
  { const gl = make(50, 50); prog(gl, 'attribute vec2 pos; void main() { gl_Position = vec4(pos, 0.0, 1.0); }', solid);
    gl.uniform4f(gl.getUniformLocation(gl.getParameter(gl.CURRENT_PROGRAM), 'col'), 0, 0.5, 1, 1);
    buf(gl, [-1, -1, 1, -1, -1, 1, 1, 1]); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); expect('simple', gl, 0, 0, 50, 50, [0, 128, 255, 255], 1);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); buf(gl, [0, 0.9, -0.9, -0.9, 0.9, -0.9]); gl.drawArrays(gl.TRIANGLES, 0, 3);
    expect('triangle centre', gl, 24, 12, 2, 2, [0, 128, 255, 255], 1); expect('triangle corner', gl, 0, 49, 1, 1, [0, 0, 0, 255]); }
  for (const opts of [{}, {alpha: false}, {premultipliedAlpha: false}]) { const gl = make(8, 8, opts);
    gl.clearColor(1, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); expect('gl-clear ' + JSON.stringify(opts), gl, 0, 0, 8, 8, [255, 0, 0, 255]);
    gl.clearColor(0, 1, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); expect('gl-clear ' + JSON.stringify(opts), gl, 0, 0, 8, 8, [0, 255, 0, 255]); }
  { const gl = make(32, 32); gl.clearColor(0.2, 0.4, 0.6, 0.8); gl.clear(gl.COLOR_BUFFER_BIT); const want = read(gl, 0, 0, 1, 1);
    for (const [x, y, w, h] of [[-5, -5, 10, 10], [27, 27, 10, 10], [-1, 10, 34, 2], [10, -1, 2, 34], [0, 0, 32, 32]]) {
      const p = new Uint8Array(w * h * 4).fill(0x77); gl.readPixels(x, y, w, h, gl.RGBA, gl.UNSIGNED_BYTE, p);
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) { const inside = x + i >= 0 && y + j >= 0 && x + i < 32 && y + j < 32;
        const got = Array.from(p.subarray(4 * (j * w + i), 4 * (j * w + i) + 4)), exp = inside ? Array.from(want) : [0x77, 0x77, 0x77, 0x77];
        if (got.join() !== exp.join()) { fails.push(`read-pixels ${[x, y, w, h]}: (${i},${j}) ${got} != ${exp}`); break; } } } }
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
def test_t17_cts_style_pages_pass_for_50_profiles(port):
    seeds = [hashlib.sha256(f"cts{i}".encode()).hexdigest()[:32] for i in range(50)]
    results = evaluate(port, CTS, (None, *seeds))
    assert results[0] == [], results[0]
    failed = {seed: r for seed, r in zip(seeds, results[1:], strict=True) if r}
    assert not failed, failed


# getImageData of each image whole, in part and past the edges, its export, and both again after putImageData of the
# whole read (patch 0048's round trip); an OffscreenCanvas too.
READBACK = """async () => {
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
}"""


@pytest.mark.skipif("noise_readback" not in webkit.features(), reason="WebKitGTK without patch 0048")
def test_get_image_data_is_noised_only_with_noise_readback(port):
    """Patch 0048, as Chromium patch 0059: with the key alone getImageData is exact; with LDS_NOISE_READBACK it is the
    export's 2D rules over the whole canvas (the translucent rule too with profile_noise_v3, patch 0074), any
    part agreeing with the whole, and after putImageData of it a read and an export give the same values again (the
    putImageData cache is not used)."""
    dev, plain = evaluate(port, READBACK)
    noised = webkit.run({**env_for(SEED_A), "noise_readback": True}, f"http://{A}:{port}/", action="call_async",
                        script=LIB + f"\nreturn JSON.stringify(await ({READBACK})());", timeout_ms=90000)  # fmt: skip
    noised = json.loads(noised["result"])
    for name, d in dev.items():
        w, h, img = d["w"], d["h"], unb64(d["img"])
        assert plain[name]["img"] == d["img"], name
        want = exported(img, w, h, SEED_A, "2d")
        n = noised[name]
        assert want != img and unb64(n["img"]) == want, name
        assert opaque(decoded(n["png"])) == opaque(want), name  # the export's pixels where the rule reads
        if name == "offscreen":
            continue
        assert unb64(n["sub"]) == crop(want, w, 7, 5, 31, 17), name
        oob = bytearray(4 * (w + 6) * (h + 5))
        for y in range(h):
            oob[4 * ((2 + y) * (w + 6) + 3) : 4 * ((2 + y) * (w + 6) + 3 + w)] = want[4 * y * w : 4 * (y + 1) * w]
        assert unb64(n["oob"]) == bytes(oob), name
        assert unb64(n["again"]) == want, name  # nothing noised twice


# The probe's keys by the LDS_NOISE_SURFACES name that covers them (patch 0074)
SURFACE_KEYS = {"canvas": ("c2d", "off2d"), "webgl": ("gl",), "audio": ("audio", "analyser", "scriptProcessor")}


def launch_env(port: int, fn: str, env: dict) -> Any:
    """`fn` awaited in one WebKit launch with the session environment `env` (lds.runtime.webkit.engine_env's input)."""
    out = webkit.run(env, f"http://{A}:{port}/", action="call_async", timeout_ms=90000,
                     script=LIB + f"\nreturn JSON.stringify(await ({fn})());")  # fmt: skip
    return json.loads(out["result"])


@pytest.mark.skipif("noise_surfaces" not in webkit.features(), reason="WebKitGTK without patch 0074")
def test_noise_only_on_the_listed_surfaces(port, monkeypatch):
    """Patch 0074, as Chromium patch 0079 (a lab profile's canvas, WebGL readback and offline audio
    each noise, config or host): with LDS_NOISE_SURFACES (the runner's value for environment.noise_surfaces) the listed
    surfaces carry the profile's noise exactly as without it, the others the device's own output byte for byte: canvas
    the 2D exports (and getImageData with LDS_NOISE_READBACK), webgl WebGL readPixels and exports, audio the offline
    render and its analyser and ScriptProcessor inputs; none: all exact; all three: 0006 as it was; a malformed value
    is ignored (every surface)."""
    base, prof = baseline(port), launch(port, PROBE, SEED_A)
    check_against_model(prof, SEED_A, base)
    assert set(prof) == {k for keys in SURFACE_KEYS.values() for k in keys}
    for listed in (["canvas"], ["webgl"], ["audio"], ["webgl", "audio"], [], ["canvas", "webgl", "audio"]):
        res = launch_env(port, PROBE, {**env_for(SEED_A), "noise_surfaces": listed})
        for surface, keys in SURFACE_KEYS.items():
            for key in keys:
                assert res[key] == (prof if surface in listed else base)[key], (listed, key)
    if "noise_readback" in webkit.features():  # getImageData is the canvas surface's
        dev = launch(port, READBACK)
        off = launch_env(port, READBACK, {**env_for(SEED_A), "noise_readback": True, "noise_surfaces": ["webgl"]})
        assert off == dev
    monkeypatch.setenv("LDS_NOISE_SURFACES", "pixels")  # inherited by the web process: ignored
    assert launch(port, PROBE, SEED_A) == prof


# A WebGL canvas read on every path: readPixels, its PNG, and drawn into a 2D canvas (alone and at an offset in a
# transparent surround) read with getImageData (patch 0080)
GL_READS = """async () => {
  const out = {};
  for (const t of ['webgl', 'webgl2']) {
    const c = canvas(64, 64), gl = c.getContext(t, {preserveDrawingBuffer: true}); drawGL(gl);
    const px = new Uint8Array(64 * 64 * 4); gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
    const copy = canvas(64, 64); copy.getContext('2d').drawImage(c, 0, 0);
    const big = canvas(80, 72); big.getContext('2d').drawImage(c, 9, 5);
    out[t] = {px: b64(px), png: c.toDataURL(), copy: pixels(copy), big: pixels(big, 9, 5, 64, 64)};
  }
  return out;
}"""


@pytest.mark.skipif("noise_readback_webgl" not in webkit.features(), reason="WebKitGTK without patch 0080")
def test_a_webgl_canvas_reads_alike_on_every_path_with_noise_readback(port):
    """Patch 0080, as Chromium patch 0101 (round 12's lie probe: a WebGL canvas drawn into a 2D canvas and read with
    getImageData differed from readPixels with readback on): with LDS_NOISE_READBACK a WebGL canvas's readPixels and
    export take the 2D rule, so they and getImageData of a 2D copy (also at an offset in a transparent surround) are
    the same pixels, the model's 2D rule over the device's; with the key alone readPixels keeps the WebGL rule."""
    dev, seed_only = evaluate(port, GL_READS)
    rb = launch_env(port, GL_READS, {**env_for(SEED_A), "noise_readback": True})
    for t, d in dev.items():
        img = M.flip_rows(unb64(d["px"]), 64, 64)
        assert img == unb64(d["copy"]) == unb64(d["big"]), t  # stock: alike
        want = exported(img, 64, 64, SEED_A, "2d")
        r = rb[t]
        assert want != img and M.flip_rows(unb64(r["px"]), 64, 64) == want == unb64(r["copy"]) == unb64(r["big"]), t
        assert opaque(decoded(r["png"])) == opaque(want), t
        s = seed_only[t]  # no readback: readPixels keeps the WebGL rule, getImageData stays exact
        assert unb64(s["px"]) == R.noise_pixels(unb64(d["px"]), 64, 64, SEED_A, "webgl") and unb64(s["copy"]) == img, t
