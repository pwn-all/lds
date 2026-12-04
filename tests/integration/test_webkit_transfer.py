"""One WebKit profile on two hosts reads the same (project rule: a profile's fingerprint, its canvas hash included, never
changes with the host; test_profile_transfer.py's idea for the LDS WebKit prefix). LDS_TRANSFER_DIR names a directory
the hosts share (copied between them). The first host resolves the profile as Device Lab does from a Safari capture on
a Mac (tests.unit's Safari WebGPU shape: the identity, Safari's text rendering and raster, WebGL's and WebGPU's caps),
with its noise seed and the font set of one font file, and keeps it there (webkit-profile.json, the font in
webkit-fonts/); every host runs that profile, records what a page reads (webkit-fingerprint-<host>.json) and compares
every value with each other host's record: canvas PNG and JPEG bytes (toDataURL, toBlob), pixels, text, WebGL's
strings, parameters, extensions, shader precision, drawn pixels and export (WebGL 2's parameters and extensions), the
default form controls' sizes and styles (Device Lab's css.form_controls), audio, WebGPU's adapter, a compute result and
its canvas, Intl. Needs the LDS WebKit prefix of the host. Between the Cocoa port (macOS) and the others the port's own
drawing is not compared (PORT_OWN: CoreGraphics, CoreText and Accelerate there, Skia, HarfBuzz and GStreamer's FFT
elsewhere, as Safari's own on a Mac); WebGL and WebGPU are (mac 0020, 0021: the same SwiftShader)."""

import json
import os
import platform
import shutil
import sys
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import webkit

TRANSFER = os.environ.get("LDS_TRANSFER_DIR")
pytestmark = [
    pytest.mark.usefixtures("webkit_engine"),
    pytest.mark.skipif(not TRANSFER, reason="LDS_TRANSFER_DIR names the directory two hosts share"),
]
HOST = f"{sys.platform}-{platform.machine().lower()}"
# what the Cocoa port draws or encodes with its own system libraries: a 2D canvas (CoreGraphics), its text (CoreText),
# audio's math (Accelerate), every canvas's PNG (ImageIO: a WebGL or WebGPU canvas's too, whose pixels are compared),
# never equal to Skia's, HarfBuzz's, GStreamer's and libpng's on GTK and Windows
PORT_OWN = frozenset({"png", "jpeg", "blob", "pixels", "text", "form", "audio", "webgl_export", "webgpu_canvas"})  # form: sizes follow the port's text metrics
FONT = "DejaVuSans.ttf"  # the session's one font file, the first host's copy (a family every host draws the same)
PROBE = r"""
const sha = async (t) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', typeof t === 'string'
  ? new TextEncoder().encode(t) : t))).map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
const c = document.createElement('canvas'); c.width = 240; c.height = 60; const x = c.getContext('2d');
x.textBaseline = 'top'; x.font = '16px "DejaVu Sans"'; x.fillStyle = '#f60'; x.fillRect(100, 1, 62, 20);
x.fillStyle = '#069'; x.fillText('Cwm fjordbank glyphs vext quiz', 2, 15); x.fillStyle = 'rgba(102, 204, 0, 0.7)';
x.beginPath(); x.moveTo(10.3, 5.7); x.lineTo(97.1, 22.9); x.bezierCurveTo(60.2, 70.4, 30.8, 10.1, 12.6, 51.3);
x.closePath(); x.fill();
const blob = new Uint8Array(await (await new Promise((r) => c.toBlob(r))).arrayBuffer());
const out = {
  png: await sha(c.toDataURL()), jpeg: await sha(c.toDataURL('image/jpeg')), blob: await sha(blob),
  pixels: await sha(new Uint8Array(x.getImageData(0, 0, 240, 60).data.buffer)),
  text: x.measureText('Cwm fjordbank glyphs vext quiz').width,
  ua: navigator.userAgent, platform: navigator.platform, languages: navigator.languages,
  hc: navigator.hardwareConcurrency, tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
  number: (1234567.891).toLocaleString(), date: new Date(0).toLocaleString(), screen: [screen.width, screen.height],
};
// WebGL (native/webkit 0071: ANGLE's Vulkan backend on the prefix's SwiftShader on every host): strings, parameters,
// extensions, shader precision, what a shader draws (antialiased edges: the resolve) and its export
const glc = document.createElement('canvas'); glc.width = 64; glc.height = 64;
const gl = glc.getContext('webgl', {preserveDrawingBuffer: true});
const GL1 = ['VERSION', 'SHADING_LANGUAGE_VERSION', 'MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE',
  'MAX_RENDERBUFFER_SIZE', 'MAX_VIEWPORT_DIMS', 'MAX_VERTEX_ATTRIBS', 'MAX_VERTEX_UNIFORM_VECTORS',
  'MAX_FRAGMENT_UNIFORM_VECTORS', 'MAX_VARYING_VECTORS', 'MAX_TEXTURE_IMAGE_UNITS', 'MAX_VERTEX_TEXTURE_IMAGE_UNITS',
  'MAX_COMBINED_TEXTURE_IMAGE_UNITS', 'ALIASED_LINE_WIDTH_RANGE', 'ALIASED_POINT_SIZE_RANGE', 'RED_BITS', 'GREEN_BITS',
  'BLUE_BITS', 'ALPHA_BITS', 'DEPTH_BITS', 'STENCIL_BITS', 'SUBPIXEL_BITS', 'SAMPLES', 'SAMPLE_BUFFERS'];
const GL2 = ['MAX_3D_TEXTURE_SIZE', 'MAX_ARRAY_TEXTURE_LAYERS', 'MAX_COLOR_ATTACHMENTS', 'MAX_DRAW_BUFFERS',
  'MAX_SAMPLES', 'MAX_UNIFORM_BUFFER_BINDINGS', 'MAX_UNIFORM_BLOCK_SIZE', 'MAX_VERTEX_UNIFORM_BLOCKS',
  'MAX_FRAGMENT_UNIFORM_BLOCKS', 'MAX_COMBINED_UNIFORM_BLOCKS', 'MAX_VARYING_COMPONENTS', 'MAX_VERTEX_OUTPUT_COMPONENTS',
  'MAX_FRAGMENT_INPUT_COMPONENTS', 'MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS',
  'MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS', 'MAX_TRANSFORM_FEEDBACK_SEPARATE_COMPONENTS', 'MAX_ELEMENT_INDEX',
  'MAX_SERVER_WAIT_TIMEOUT', 'MAX_TEXTURE_LOD_BIAS', 'MIN_PROGRAM_TEXEL_OFFSET', 'MAX_PROGRAM_TEXEL_OFFSET',
  'MAX_ELEMENTS_INDICES', 'MAX_ELEMENTS_VERTICES', 'UNIFORM_BUFFER_OFFSET_ALIGNMENT',
  'MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS', 'MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS', 'MAX_VERTEX_UNIFORM_COMPONENTS',
  'MAX_FRAGMENT_UNIFORM_COMPONENTS'];
const params = (g, names) => names.map((n) => `${n}=${g.getParameter(g[n])}`);
if (gl) {
  const prec = ['VERTEX_SHADER', 'FRAGMENT_SHADER'].flatMap((s) => ['LOW_FLOAT', 'MEDIUM_FLOAT', 'HIGH_FLOAT',
    'LOW_INT', 'MEDIUM_INT', 'HIGH_INT'].map((t) => { const f = gl.getShaderPrecisionFormat(gl[s], gl[t]);
    return `${s}.${t}=${f.rangeMin},${f.rangeMax},${f.precision}`; }));
  const sh = (type, src) => { const o = gl.createShader(type); gl.shaderSource(o, src); gl.compileShader(o); return o; };
  const prog = gl.createProgram();
  gl.attachShader(prog, sh(gl.VERTEX_SHADER, 'attribute vec2 p; varying vec2 v; void main() { v = p; gl_Position = vec4(p, 0.0, 1.0); }'));
  gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, `precision highp float; varying vec2 v; void main() {
    float a = sin(v.x * 12.3) + cos(v.y * 7.1) * exp(v.x * 0.7);
    gl_FragColor = vec4(fract(a * 3.7), fract(sin(dot(v, vec2(12.9898, 78.233))) * 43758.5453), abs(a) / 3.0, 1.0); }`));
  gl.linkProgram(prog); gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-0.9, -0.8, 0.85, -0.3, -0.2, 0.9]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.clearColor(0.1, 0.2, 0.3, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES, 0, 3);
  const px = new Uint8Array(64 * 64 * 4); gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
  out.webgl = [gl.getParameter(gl.VENDOR), gl.getParameter(gl.RENDERER), await sha(params(gl, GL1).join('|')),
    await sha(gl.getSupportedExtensions().join(',')), await sha(prec.join('|')), await sha(px)];
  out.webgl_export = await sha(glc.toDataURL());
  out.webgl_params = params(gl, GL1); out.webgl_extensions = gl.getSupportedExtensions(); out.webgl_precision = prec;
}
const gl2 = document.createElement('canvas').getContext('webgl2');
out.webgl2 = gl2 && [params(gl2, GL1.concat(GL2)), gl2.getSupportedExtensions()];
// default form controls as Device Lab's probe measures them (css.form_controls: 0037, 0045; a macOS select's and
// button's heights follow the system font, here the session's one font file)
const ctl = (tag, type) => { const e = document.createElement(tag); if (type) e.type = type; document.body.append(e); return e; };
const [field, box, range, sel, button, bar] = [ctl('input'), ctl('input', 'checkbox'), ctl('input', 'range'),
  ctl('select'), ctl('button'), ctl('progress')];
sel.append(new Option('Cwm fjordbank'));
const rect = (e) => { const r = e.getBoundingClientRect(); return [r.width, r.height]; };
out.form = {field: rect(field), box: rect(box), range: rect(range), select: rect(sel), button: rect(button), bar: rect(bar),
  styles: [field, sel, button].map((e) => { const c = getComputedStyle(e); return [c.fontFamily, c.fontSize, c.paddingLeft,
    c.paddingTop, c.borderTopWidth, c.lineHeight].join('|'); })};
for (const e of [field, box, range, sel, button, bar]) e.remove();
const ac = new OfflineAudioContext(1, 4500, 44100); const o = ac.createOscillator(); o.type = 'triangle';
o.frequency.value = 1e4; const k = ac.createDynamicsCompressor(); o.connect(k); k.connect(ac.destination); o.start(0);
const d = (await ac.startRendering()).getChannelData(0); let audio = 0;
for (let i = 4000; i < 4500; i++) audio += Math.abs(d[i]);
out.audio = audio.toFixed(6);
const a = navigator.gpu && await navigator.gpu.requestAdapter();
if (a) {
  out.webgpu = [a.info.vendor, a.info.architecture, [...a.features].join(','), a.limits.maxBindGroups];
  const dev = await a.requestDevice();
  const m = dev.createShaderModule({code: `@group(0) @binding(0) var<storage, read_write> o: array<f32>;
    @compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3u) {
      let v = f32(id.x) * 0.0137 - 7.0; o[id.x] = sin(v) + cos(v * 1.3) * exp(v * 0.05) + sqrt(abs(v)); }`});
  const p = dev.createComputePipeline({layout: 'auto', compute: {module: m, entryPoint: 'main'}});
  const buf = dev.createBuffer({size: 4096, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC});
  const rb = dev.createBuffer({size: 4096, usage: GPUBufferUsage.COPY_DST | GPUBufferUsage.MAP_READ});
  let e = dev.createCommandEncoder(); const cp = e.beginComputePass(); cp.setPipeline(p);
  cp.setBindGroup(0, dev.createBindGroup({layout: p.getBindGroupLayout(0), entries: [{binding: 0, resource: {buffer: buf}}]}));
  cp.dispatchWorkgroups(16); cp.end(); e.copyBufferToBuffer(buf, 0, rb, 0, 4096); dev.queue.submit([e.finish()]);
  await rb.mapAsync(GPUMapMode.READ); out.webgpu_compute = await sha(new Uint8Array(rb.getMappedRange().slice(0)));
  const g = document.createElement('canvas'); g.width = 64; g.height = 48; const ctx = g.getContext('webgpu');
  ctx.configure({device: dev, format: 'bgra8unorm', alphaMode: 'premultiplied'});
  e = dev.createCommandEncoder(); const r = e.beginRenderPass({colorAttachments: [{view: ctx.getCurrentTexture()
    .createView(), loadOp: 'clear', storeOp: 'store', clearValue: {r: 0.2, g: 0.4, b: 0.6, a: 0.8}}]});
  r.end(); dev.queue.submit([e.finish()]); await dev.queue.onSubmittedWorkDone();
  out.webgpu_canvas = await sha(g.toDataURL());
  const gp = document.createElement('canvas'); gp.width = 64; gp.height = 48; const gx = gp.getContext('2d');
  gx.drawImage(g, 0, 0); out.webgpu_canvas_pixels = await sha(new Uint8Array(gx.getImageData(0, 0, 64, 48).data.buffer));
}
return JSON.stringify(out);
"""


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<!doctype html><meta charset=utf-8><title>transfer</title><p>LDS"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def profile() -> dict:
    """The session Device Lab would run for a Safari capture on a Mac: the resolver's env, the device and the surface."""
    from lds.devicelab import engines
    from lds.devicelab.resolve import HostInfo, resolve
    from lds.devicelab.schemas import LabProfileCreate
    from lds.services.consistency import host_os
    from tests.unit.test_devicelab_engines import docs_of, safari_webgpu

    docs = docs_of(safari_webgpu())
    host = HostInfo(host_os(), None, True, {"DejaVu Sans"}, webkit=True, webkit_features=webkit.features())
    r = resolve(LabProfileCreate(name="transfer", source_snapshot_id="s1"), {"s1": docs["gpu"]}, host)
    env = r.env.model_dump(mode="json", exclude_none=True) if r.env else {}
    # its zone is the profile's (a session without an exit route would follow this host's own: the hosts' differ);
    # WebGL on the prefix's SwiftShader: a Mac's own GPU (two modes) changes with the host
    env |= {"noise_seed": "transfer-0001", "fonts": {"families": ["DejaVu Sans"], "aliases": {}},
            "timezone": "Europe/Berlin", "follow_exit": False, "webgl": "swiftshader"}
    return {"env": env, "device": engines.session_device(docs, env), "surface": engines.webkit_surface(docs, webkit.features())}


def test_a_webkit_profile_reads_the_same_on_every_host():
    shared = Path(TRANSFER or ".")
    fonts = shared / "webkit-fonts"
    if not (fonts / FONT).is_file():  # the first host's copy of the font every host then draws with
        named = os.environ.get("LDS_TRANSFER_FONT")  # a DejaVu Sans file (Windows and macOS have no /usr/share/fonts)
        found = Path(named) if named else next(Path("/usr/share/fonts").rglob(FONT), None)
        if not (found and found.is_file()):
            pytest.skip(f"{FONT} is neither in {fonts} nor on this host (LDS_TRANSFER_FONT names one)")
        fonts.mkdir(parents=True, exist_ok=True)
        shutil.copy2(found, fonts / FONT)
    saved = shared / "webkit-profile.json"
    if not saved.is_file():  # this host makes the profile; the others import it
        saved.write_text(json.dumps(profile(), indent=1, sort_keys=True))
    run = json.loads(saved.read_text())
    # never this host's own fonts: font-following values (text, a select's and button's height) differ between hosts'
    # fonts, as a profile resolved on each host against its own fonts does (7, 20 or 22 px for a Mac select)
    assert run["env"]["fonts"]["families"] == ["DejaVu Sans"] and (fonts / FONT).is_file(), run["env"].get("fonts")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = webkit.run(run["env"], f"http://127.0.0.1:{server.server_port}/", action="call_async", script=PROBE,
                         font_dir=fonts, device=run["device"], timeout_ms=90000, **run["surface"])  # fmt: skip
    finally:
        server.shutdown()
    mine = json.loads(out["result"])
    (shared / f"webkit-fingerprint-{HOST}.json").write_text(json.dumps(mine, indent=1, sort_keys=True))
    others = {p.stem.removeprefix("webkit-fingerprint-"): json.loads(p.read_text())
              for p in shared.glob("webkit-fingerprint-*.json") if p.stem != f"webkit-fingerprint-{HOST}"}  # fmt: skip
    if not others:
        pytest.skip(f"recorded {HOST}'s values in {shared}: copy the directory to another host and run there")
    for host, theirs in others.items():
        own = PORT_OWN if host.startswith("darwin") != HOST.startswith("darwin") else frozenset()
        keys = sorted((mine.keys() | theirs.keys()) - own)
        differs = {k: (mine.get(k), theirs.get(k)) for k in keys if mine.get(k) != theirs.get(k)}
        if listed := sorted(k for k in own if mine.get(k) != theirs.get(k)):  # named in the report, never dropped silently
            warnings.warn(f"{host} -> {HOST}: documented port-own differences {listed} (Cocoa's CoreGraphics, CoreText, "
                          "Accelerate, ImageIO)", stacklevel=1)  # fmt: skip
        assert differs == {}, (host, differs)
