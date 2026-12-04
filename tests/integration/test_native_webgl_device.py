"""LDS-patched Chromium: the device's WebGL in the real browser.

Patch 0020 (feature webgl_caps_angle): the limits, shader precision formats and per-format sample counts of
--lds-webgl-caps are set in ANGLE for every WebGL context (canvas, OffscreenCanvas, worker; WebGL1 and WebGL2), so
getParameter, ANGLE's validation and the shader compiler's built-in constants all show them; values below the
context's OpenGL ES minimum are ignored, non-WebGL contexts keep the host's caps, the switch also arrives through
--lds-switches-file, and an inherited LDS_ANGLE_CAPS changes nothing. Patch 0021: --lds-webgl-max-contexts limits a
page's active contexts (workers keep 4). Patch 0022: --lds-media-hw answers decodingInfo's powerEfficient. The GPU
process's cgroup quota (lds.platform.linux.cgroup.gpu_cgroup) slows WebGL rendering and nothing else: it needs a
delegated cgroup (run in systemd-run --scope -p Delegate=yes as lds, docs/DEVELOPMENT.md) and skips without one.
Launched directly with Playwright. Runs as a regular user (sandbox).
"""

import base64
import json
import os
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psutil
import pytest

from lds.platform.linux import cgroup
from lds.runtime.host import gpu_pids
from lds.schemas.environment import SAMPLE_FORMATS
from tests.conftest import NATIVE_CHROME, chrome_refuses, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> list[str]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())["features"]
    except (OSError, ValueError, KeyError):
        return []


pytestmark = [pytest.mark.chromium]
needs = {f: pytest.mark.skipif(f not in _features(), reason=f"no LDS Chromium build with {f}")
         for f in ("webgl_caps_angle", "webgl_max_contexts", "media_hw", "webgl_caps_samples_max",
                   "webgl_caps_ext_params")}  # fmt: skip

LIMITS = ["MAX_VERTEX_ATTRIBS", "MAX_TEXTURE_IMAGE_UNITS", "MAX_DRAW_BUFFERS", "MAX_COLOR_ATTACHMENTS",
          "MAX_VERTEX_UNIFORM_VECTORS", "MAX_VARYING_VECTORS", "MAX_TEXTURE_SIZE", "MAX_SAMPLES", "MAX_ELEMENT_INDEX",
          "MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS", "MAX_UNIFORM_BLOCK_SIZE"]  # fmt: skip
CAPS = {
    "limits": {
        "MAX_VERTEX_ATTRIBS": 8,  # WebGL1 (ES 2.0 minimum 8); WebGL2 ignores it (ES 3.0 minimum 16)
        "MAX_TEXTURE_IMAGE_UNITS": 16,
        "MAX_DRAW_BUFFERS": 4,
        "MAX_COLOR_ATTACHMENTS": 4,
        "MAX_VERTEX_UNIFORM_VECTORS": 256,
        "MAX_VARYING_VECTORS": 15,
        "MAX_TEXTURE_SIZE": 4096,
        "MAX_ELEMENT_INDEX": 16777215,
        "MAX_UNIFORM_BLOCK_SIZE": 16384,
        "MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS": 2147483647,  # reported only: above the host's
    },
    "precision": {"VERTEX_SHADER.HIGH_INT": [16, 16, 0], "FRAGMENT_SHADER.HIGH_FLOAT": [62, 62, 16]},  # WebGL1 only
    "samples": {str(SAMPLE_FORMATS["RGBA16F"]): [], str(SAMPLE_FORMATS["RGBA8"]): []},  # RGBA8: ES 3.0 keeps 4
}

# Runs in a page and in a worker: what each context reports and what its shaders and validation do with it.
PROBE = r"""
function probe(make) {
  const LIMITS = LIMITS_JSON;
  const out = {};
  for (const type of ['webgl', 'webgl2']) {
    const gl = make(type, 4, 4);
    const gl2 = type === 'webgl2';
    const db = gl2 ? null : gl.getExtension('WEBGL_draw_buffers');
    const r = {limits: {}};
    for (const n of LIMITS) {
      const e = gl2 ? gl[n] : (n === 'MAX_DRAW_BUFFERS' || n === 'MAX_COLOR_ATTACHMENTS') ? db[n + '_WEBGL'] : gl[n];
      if (e) r.limits[n] = gl.getParameter(e);
    }
    const p = (s, k) => { const f = gl.getShaderPrecisionFormat(gl[s], gl[k]); return [f.rangeMin, f.rangeMax, f.precision]; };
    r.precision = [p('VERTEX_SHADER', 'HIGH_INT'), p('FRAGMENT_SHADER', 'HIGH_FLOAT'), p('FRAGMENT_SHADER', 'MEDIUM_FLOAT')];
    // the shader compiler's constants: a point whose colour is gl_MaxVertexAttribs, gl_MaxTextureImageUnits, gl_MaxDrawBuffers
    const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
    const prog = gl.createProgram();
    gl.attachShader(prog, sh(gl.VERTEX_SHADER, 'varying float v; void main() { v = float(gl_MaxVertexAttribs); gl_PointSize = 4.0; gl_Position = vec4(0.0, 0.0, 0.0, 1.0); }'));
    gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, 'precision mediump float; varying float v; void main() { gl_FragColor = vec4(v, float(gl_MaxTextureImageUnits), float(gl_MaxDrawBuffers), 255.0) / 255.0; }'));
    gl.linkProgram(prog);
    gl.useProgram(prog);
    gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.POINTS, 0, 1);
    const px = new Uint8Array(4); gl.readPixels(1, 1, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    r.shader = Array.from(px).slice(0, 3);
    const err = f => { while (gl.getError()) {} f(); return gl.getError(); };
    const A = r.limits.MAX_VERTEX_ATTRIBS;
    r.enforced = {attribs: [err(() => gl.enableVertexAttribArray(A - 1)), err(() => gl.enableVertexAttribArray(A))]};
    gl.disableVertexAttribArray(A - 1);
    if (gl2) {
      gl.getExtension('EXT_color_buffer_float');
      const s = f => Array.from(gl.getInternalformatParameter(gl.RENDERBUFFER, gl[f], gl.SAMPLES));
      r.samples = {RGBA16F: s('RGBA16F'), RGBA8: s('RGBA8'), RGBA32F: s('RGBA32F')};
      gl.bindRenderbuffer(gl.RENDERBUFFER, gl.createRenderbuffer());
      r.enforced.msaa16f = err(() => gl.renderbufferStorageMultisample(gl.RENDERBUFFER, 4, gl.RGBA16F, 4, 4));
      r.enforced.msaa8 = err(() => gl.renderbufferStorageMultisample(gl.RENDERBUFFER, 4, gl.RGBA8, 4, 4));
      gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
      r.enforced.drawBuffers = [err(() => gl.drawBuffers(new Array(r.limits.MAX_DRAW_BUFFERS).fill(gl.NONE))),
                                err(() => gl.drawBuffers(new Array(r.limits.MAX_DRAW_BUFFERS + 1).fill(gl.NONE)))];
    }
    out[type] = r;
  }
  const c2 = make('2d', 5000, 1);
  c2.fillStyle = '#00f'; c2.fillRect(4999, 0, 1, 1);
  out.canvas2d = Array.from(c2.getImageData(4999, 0, 1, 1).data);
  return out;
}
""".replace("LIMITS_JSON", json.dumps(LIMITS))

MAIN = """async () => {
  PROBE_SRC
  const canvas = probe((t, w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h; return c.getContext(t); });
  const offscreen = probe((t, w, h) => new OffscreenCanvas(w, h).getContext(t));
  const src = PROBE_JSON + `; postMessage(probe((t, w, h) => new OffscreenCanvas(w, h).getContext(t)));`;
  const worker = await new Promise((resolve, reject) => {
    const w = new Worker(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})));
    w.onmessage = e => resolve(e.data);
    w.onerror = e => reject(new Error(e.message));
  });
  return {canvas, offscreen, worker};
}""".replace("PROBE_SRC", PROBE).replace("PROBE_JSON", json.dumps(PROBE))

# The capture page's probe (collect/gpu.ts maxContexts), on the main thread and in a worker.
CONTEXTS = r"""async () => {
  const count = `(() => { const made = []; for (let i = 0; i < 33; i++) {
      const gl = (typeof document === 'undefined' ? new OffscreenCanvas(1, 1) : document.createElement('canvas')).getContext('webgl');
      gl.clear(gl.COLOR_BUFFER_BIT); gl.flush(); made.push(gl);
      if (made[0].isContextLost()) { const n = made.filter(g => !g.isContextLost()).length;
        for (const g of made) g.getExtension('WEBGL_lose_context')?.loseContext(); return n; } }
    return null; })()`;
  const main = eval(count);
  const worker = await new Promise(res => {
    const w = new Worker(URL.createObjectURL(new Blob([`postMessage(${count})`])));
    w.onmessage = e => res(e.data);
  });
  return {main, worker};
}"""

DECODE = r"""async () => {
  const out = {};
  for (const ct of ['video/mp4; codecs="avc1.640028"', 'video/webm; codecs="vp8"', 'video/webm; codecs="vp09.00.10.08"',
                    'video/mp4; codecs="av01.0.05M.08"', 'video/mp4; codecs="hvc1.1.6.L93.B0"']) {
    const r = await navigator.mediaCapabilities.decodingInfo({type: 'file', video: {contentType: ct, width: 1920,
      height: 1080, bitrate: 5000000, framerate: 30}});
    out[ct.split('"')[1].split('.')[0]] = [r.supported, r.powerEfficient];
  }
  return out;
}"""


def b64(doc: object) -> str:
    return base64.b64encode(json.dumps(doc).encode()).decode()


# The host's caps are SwiftShader's on every OS (a GPU's differ per machine: D3D11's MAX_VIEWPORT_DIMS exceeds its
# MAX_RENDERBUFFER_SIZE, its texture units are 16), as on a host without a GPU.
SWIFTSHADER = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-features=SkiaGraphite"]

async def run(expression: str, *args: str, env: dict[str, str] | None = None) -> dict:
    from playwright.async_api import async_playwright

    chromium_or_skip()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=[*SWIFTSHADER, *args],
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


_base: dict = {}


async def baseline() -> dict:
    if not _base:
        _base.update(await run(MAIN))
    return _base


@needs["webgl_caps_angle"]
async def test_limits_precision_and_samples_in_every_context():
    base = await baseline()
    res = await run(MAIN, "--lds-webgl-caps=" + b64(CAPS))
    host2 = base["canvas"]["webgl2"]["limits"]
    assert host2["MAX_TEXTURE_IMAGE_UNITS"] > 16 and host2["MAX_DRAW_BUFFERS"] > 4  # the switch lowers them here
    assert host2["MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS"] < 2147483647
    for where in ("canvas", "offscreen", "worker"):
        for t in ("webgl", "webgl2"):
            got, host = res[where][t], base[where][t]
            want = {**host["limits"], **{k: v for k, v in CAPS["limits"].items() if k in host["limits"]}}
            if t == "webgl2":
                want["MAX_VERTEX_ATTRIBS"] = host["limits"]["MAX_VERTEX_ATTRIBS"]  # below ES 3.0's 16: ignored
            assert got["limits"] == want, (where, t)
            # the compiler's constants follow the lowered limits
            assert got["shader"] == [want["MAX_VERTEX_ATTRIBS"], 16, 4], (where, t, got["shader"])
            assert host["shader"] == [host["limits"]["MAX_VERTEX_ATTRIBS"], host["limits"]["MAX_TEXTURE_IMAGE_UNITS"],
                                      host["limits"]["MAX_DRAW_BUFFERS"]]  # fmt: skip
            assert got["enforced"]["attribs"] == [0, 0x0501], (where, t)  # INVALID_VALUE one above the limit
            if t == "webgl":
                assert got["precision"][:2] == [[16, 16, 0], [62, 62, 16]], (where, got["precision"])
            else:  # below GLSL ES 3.00's minimum: WebGL2 keeps the host's
                assert got["precision"] == host["precision"], (where, got["precision"])
                assert got["samples"] == {"RGBA16F": [], "RGBA8": [4], "RGBA32F": host["samples"]["RGBA32F"]}
                assert host["samples"]["RGBA16F"] == [4]
                assert (got["enforced"]["msaa16f"], got["enforced"]["msaa8"]) == (0x0502, 0)  # INVALID_OPERATION
                assert got["enforced"]["drawBuffers"] == [0, 0x0501]
        assert res[where]["canvas2d"] == [0, 0, 255, 255]  # a 2D canvas keeps the host's size limits


@needs["webgl_caps_angle"]
async def test_the_switches_file_reaches_the_gpu_process_and_an_inherited_variable_does_nothing():
    base = await baseline()
    if "switches_file" not in _features():
        pytest.skip("this build lacks switches_file")
    with tempfile.TemporaryDirectory(prefix="lds-g1-") as d:
        f = Path(d) / "switches.json"
        f.write_text(json.dumps({"lds-webgl-caps": b64({"limits": {"MAX_VERTEX_ATTRIBS": 8}})}))
        f.chmod(0o600)
        res = await run(MAIN, f"--lds-switches-file={f}")
    for where in ("canvas", "worker"):
        assert res[where]["webgl"]["limits"]["MAX_VERTEX_ATTRIBS"] == 8, where
    res = await run(MAIN, env={"LDS_ANGLE_CAPS": "MAX_VERTEX_ATTRIBS=8 MAX_TEXTURE_SIZE=64"})
    assert res["canvas"]["webgl"]["limits"] == base["canvas"]["webgl"]["limits"]


EXTRAS = r"""() => {
  const gl = document.createElement('canvas').getContext('webgl2', {antialias: false});
  const ani = gl.getExtension('EXT_texture_filter_anisotropic'), cull = gl.getExtension('WEBGL_clip_cull_distance');
  const samples = Array.from(gl.getInternalformatParameter(gl.RENDERBUFFER, gl.RGBA8, gl.SAMPLES));
  const rb = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
  gl.renderbufferStorageMultisample(gl.RENDERBUFFER, Math.max(...samples) * 2, gl.RGBA8, 4, 4);
  return {maxSamples: gl.getParameter(gl.MAX_SAMPLES), samples, above: gl.getError(),
          point: Array.from(gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)),
          aniso: ani && gl.getParameter(ani.MAX_TEXTURE_MAX_ANISOTROPY_EXT),
          lod: gl.getParameter(gl.MAX_TEXTURE_LOD_BIAS),
          clip: cull && [gl.getParameter(cull.MAX_CLIP_DISTANCES_WEBGL), gl.getParameter(cull.MAX_CULL_DISTANCES_WEBGL),
                         gl.getParameter(cull.MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL)]};
}"""


@needs["webgl_caps_samples_max"]
@needs["webgl_caps_ext_params"]
async def test_no_sample_count_above_max_samples_and_the_extension_values_are_lowered():
    """A device's MAX_SAMPLES without per-format counts (an older capture) lowers every format's counts, so
    getInternalformatParameter(SAMPLES) never lists more and a renderbuffer above it fails; section 7: point size,
    anisotropy, LOD bias and clip/cull distances take the device's lower values (cull and combined 0, as Chrome on a
    Mac reports them: ANGLE on Metal), each enforced by
    getParameter as ANGLE reports it; above the host's they keep the host's."""
    base = await run(EXTRAS)
    caps = {"limits": {"MAX_SAMPLES": 4, "ALIASED_POINT_SIZE_RANGE": 511, "MAX_TEXTURE_MAX_ANISOTROPY_EXT": 8,
                       "MAX_TEXTURE_LOD_BIAS": 15, "MAX_CLIP_DISTANCES_WEBGL": 8, "MAX_CULL_DISTANCES_WEBGL": 0,
                       "MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL": 0}}  # fmt: skip
    res = await run(EXTRAS, "--lds-webgl-caps=" + b64(caps), "--lds-swiftshader=limits")
    assert res["maxSamples"] == 4 and max(res["samples"]) <= 4 and res["above"] != 0, res
    assert res["point"] == [1, min(511, base["point"][1])] and res["aniso"] == min(8, base["aniso"]), (res, base)
    assert res["lod"] == min(15, base["lod"]), (res, base)
    if base["clip"]:
        assert res["clip"] == [min(8, base["clip"][0]), 0, 0], (res, base)


@needs["webgl_max_contexts"]
async def test_active_context_limit_on_the_page_not_in_workers():
    assert await run(CONTEXTS) == {"main": 16, "worker": 4}  # Chromium on desktop
    assert await run(CONTEXTS, "--lds-webgl-max-contexts=8") == {"main": 8, "worker": 4}  # Chrome on Android


@needs["media_hw"]
async def test_decoding_info_power_efficient():
    """0022: powerEfficient follows --lds-media-hw for the codecs this build decodes itself, whatever this host's
    decoders (a Linux server has none; a Mac's VideoToolbox decodes them all); HEVC, which it does not decode without
    0058's switch, keeps this host's answer."""
    base = await run(DECODE)
    if sys.platform.startswith("linux"):
        assert base == {
            "avc1": [True, False],
            "vp8": [True, False],
            "vp09": [True, False],
            "av01": [True, False],
            "hvc1": [False, False],
        }  # fmt: skip  (no hardware decoder on this host)
    own = ("avc1", "vp8", "vp09", "av01")  # media::IsDecoderBuiltInVideoCodec
    got = await run(DECODE, "--lds-media-hw=h264,vp9,hevc")
    assert got == {**base, **{c: [True, c in ("avc1", "vp09")] for c in own}}, (base, got)
    assert await run(DECODE, "--lds-media-hw=") == {**base, **{c: [True, False] for c in own}}


@pytest.mark.parametrize("switch", [
    "--lds-webgl-max-contexts=0", "--lds-webgl-max-contexts=8x", "--lds-media-hw=h265", "--lds-media-hw=H264",
    "--lds-webgl-caps=" + b64({"precision": {"VERTEX_SHADER.HIGH_INT": [16, 16]}}),
    "--lds-webgl-caps=" + b64({"samples": {"32856": 4}}), "--lds-webgl-caps=" + b64({"limits": {"a b": 1}}),
])  # fmt: skip
def test_malformed_switches_stop_the_browser(switch):
    if not {"webgl_caps_angle", "webgl_max_contexts", "media_hw"} <= set(_features()):
        pytest.skip("this build lacks the device WebGL patches")
    chromium_or_skip()
    assert chrome_refuses(NATIVE, switch)


FILL = r"""() => {
  const c = document.createElement('canvas'); c.width = c.height = 1024;
  const gl = c.getContext('webgl');
  const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
  const p = gl.createProgram();
  gl.attachShader(p, sh(gl.VERTEX_SHADER, 'attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }'));
  gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'precision highp float; void main() { float x = gl_FragCoord.x;' +
    ' for (int i = 0; i < 64; i++) { x = sin(x) * 1.5 + cos(x * 0.7); } gl_FragColor = vec4(fract(x), 0.0, 0.0, 1.0); }'));
  gl.bindAttribLocation(p, 0, 'a'); gl.linkProgram(p); gl.useProgram(p);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const px = new Uint8Array(4);
  const t0 = performance.now();
  for (let i = 0; i < 8; i++) { gl.drawArrays(gl.TRIANGLES, 0, 3); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); }
  const gpu = performance.now() - t0;
  const t1 = performance.now(); let h = 0; for (let i = 0; i < 2e7; i++) h = (h * 31 + i) | 0;
  return {gpu, cpu: performance.now() - t1, h};
}"""


async def test_the_gpu_process_quota_slows_webgl_only():
    """lds.runtime.host's mechanism: the GPU process (found among the browser's descendants) joins a cgroup of its
    own; at 1/16 of this host's CPUs (fewer than SwiftShader's threads use) its WebGL rendering takes several times
    longer, the page's own JavaScript does not. How much a rate slows depends on how many CPUs the GPU process used
    unthrottled: Device Lab calibrates the rate on the GPU benchmarks."""
    chromium_or_skip()
    ok, where = cgroup.status()
    if not ok:
        pytest.skip(f"{where}: run as lds in systemd-run --scope -p User=lds -p Delegate=yes (docs/DEVELOPMENT.md)")
    from playwright.async_api import async_playwright

    marker = f"--sg-g1-test={uuid.uuid4().hex}"  # finds the browser process; Chromium ignores the switch
    cg = cgroup.gpu_cgroup(uuid.uuid4().hex[:12])
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=[marker])
            try:
                page = await browser.new_page()
                root = next(p for p in psutil.process_iter(["cmdline"]) if marker in (p.info["cmdline"] or [])
                            and not any(a.startswith("--type=") for a in p.info["cmdline"]))  # fmt: skip
                await page.evaluate(FILL)  # warm up: shaders compiled, the GPU process started
                pids = gpu_pids(root.pid)
                assert pids and cgroup.join(cg, pids) == pids

                async def median(rate: float) -> tuple[float, float]:
                    cgroup.set_share(cg, rate)
                    runs = [await page.evaluate(FILL) for _ in range(5)]
                    return statistics.median(r["gpu"] for r in runs), statistics.median(r["cpu"] for r in runs)

                gpu1, cpu1 = await median(1)
                gpu16, cpu16 = await median(16)
                assert (cg / "cgroup.procs").read_text().split() == [str(p) for p in pids]
            finally:
                await browser.close()
    finally:
        for _ in range(100):  # the GPU process exits with the browser
            if not (cg / "cgroup.procs").read_text().split():
                break
            time.sleep(0.05)
        cgroup.remove(cg)
    assert gpu16 > 2.5 * gpu1, (gpu1, gpu16)
    assert cpu16 < 1.5 * cpu1, (cpu1, cpu16)  # the renderer's main thread is not in the quota


async def test_the_runtime_host_runs_the_gpu_process_under_the_profiles_quota(tmp_path):
    """env.gpu_throttling_rate: the runtime host moves the GPU process into a cgroup of its own at start, changes its
    rate live (gpu_quota.update, Device Lab's calibration) and removes the cgroup when the run ends."""
    chromium_or_skip()
    ok, where = cgroup.status()
    if not ok:
        pytest.skip(f"{where}: run as lds in systemd-run --scope -p User=lds -p Delegate=yes (docs/DEVELOPMENT.md)")
    from lds.core.errors import LdsError
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    (tmp_path / "ud").mkdir()
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TMPDIR": str(tmp_path)}
    spec = RuntimeSpec(profile_id=uuid.uuid4().hex, chrome_path=str(NATIVE), args=[], env=env, headless=True,
                       user_data_dir=str(tmp_path / "ud"), lock_path=str(tmp_path / "l"), log_dir=str(tmp_path),
                       socket_path=str(tmp_path / "s"), status_path=str(tmp_path / "st"),
                       environment={"gpu_throttling_rate": 4})  # fmt: skip
    rt = RuntimeHost(spec, install_signal_handlers=False)
    try:
        await rt._launch()
        q = rt.gpu_quota
        assert q is not None and q["error"] is None and q["pids"], q
        cg = Path(q["cgroup"])
        assert cg.name == f"lds-gpu-{spec.profile_id[:13]}" and cg.parent == Path(where)
        assert rt.proc is not None and sorted(q["pids"]) == sorted(gpu_pids(rt.proc.pid))
        assert (cg / "cgroup.procs").read_text().split() == [str(p) for p in q["pids"]]
        quota = round(cgroup.PERIOD * (os.cpu_count() or 1) / 4)
        assert (cg / "cpu.max").read_text().split() == [str(max(1000, quota)), str(cgroup.PERIOD)]
        assert (await rt.m_gpu_quota_update({"rate": 1}))["rate"] == 1
        assert (cg / "cpu.max").read_text().split()[0] == "max"
        with pytest.raises(LdsError, match=r"1\.\.20"):
            await rt.m_gpu_quota_update({"rate": 50})
        assert (await rt.m_status({}))["gpu_quota"]["cgroup"] == str(cg)
    finally:
        await rt._close_browser()
        if rt.gpu_quota and rt.gpu_quota["cgroup"]:
            cgroup.remove(Path(rt.gpu_quota["cgroup"]))
    assert not cg.exists()
