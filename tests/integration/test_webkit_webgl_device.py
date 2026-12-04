"""The device's WebGL on a real WebKit engine (LDS WebKit patches 0018 and 0019; 0017's workers are
tests/integration/test_webkit_worker_values.py). Proof tests of the final build: each skips, saying which patch it
needs, unless the prefix the backend loads has it (its lds-webkit.json lists the patch and the verified library has its
parameter names: webkit.build_info, webkit.features), and then shows the effect in the page, in the engine itself:

- 0018: getExtension/getSupportedExtensions give only the device's extensions (on WebGL 1 and 2), a device without
  WebGL 2 gets null for every canvas, OffscreenCanvas and worker, the limits are lowered where getParameter reports
  them, ANGLE enforces them (a texture above MAX_TEXTURE_SIZE is INVALID_VALUE) and the shader compiler's built-ins
  follow them (gl_MaxTextureImageUnits drawn into a pixel), a device value above the host's is never raised, and
  getShaderPrecisionFormat reports the device's formats;
- 0019: WEBGL_debug_shaders gives Metal (MSL) while the same shader still renders through GL;
- 0046: WEBGL_depth_texture for a device whose WebGL 1 has it, on ANGLE's GL_ANGLE_depth_texture;
- 0071: WebGL on ANGLE's Vulkan backend and the prefix's SwiftShader, no GL or GPU driver of this host;
- the Device Lab verify of a Safari device: every WebGL row it plans is APPLIED, or UNSUPPORTED with this host's own
  reason (an extension or limit the host lacks), never a MISMATCH.
Without the parameters the same probes show the stock values (the control).
"""

import json

import pytest

from lds.runtime import webkit
from lds.schemas.environment import WEBKIT_CLAMPABLE_LIMITS

pytestmark = pytest.mark.usefixtures("webkit_engine")  # the patched WebKitGTK: a stock library fails, none skips

PATCHES = {
    "webgl_workers": "0017-lds-webgl-in-workers.patch",
    "webgl_caps": "0018-lds-webgl-caps.patch",
    "webgl_msl": "0019-lds-webgl-msl.patch",
    "webgl_swiftshader": "0071-lds-webgl-swiftshader.patch",
}


def needs(feature: str) -> None:
    info = webkit.build_info() or {}
    if PATCHES[feature] not in (info.get("patches") or []) or feature not in webkit.features():
        pytest.skip(f"needs native/webkit/patches/{PATCHES[feature]} (feature {feature}) in the LDS WebKitGTK prefix "
                    f"this host loads ({info.get('prefix') or 'none'}): built with the next prefix")  # fmt: skip


# One page, every value the tests read; a texture of 2x the allowed size and a shader that draws its built-in.
PAGE = r"""
const out = {};
for (const kind of ['webgl', 'webgl2']) {
  const gl = document.createElement('canvas').getContext(kind, {preserveDrawingBuffer: true});
  if (!gl) { out[kind] = null; continue; }
  const P = {};
  for (const s of ['VERTEX_SHADER', 'FRAGMENT_SHADER'])
    for (const t of ['LOW_FLOAT', 'MEDIUM_FLOAT', 'HIGH_FLOAT', 'LOW_INT', 'MEDIUM_INT', 'HIGH_INT']) {
      const f = gl.getShaderPrecisionFormat(gl[s], gl[t]); P[s + '.' + t] = [f.rangeMin, f.rangeMax, f.precision]; }
  const L = {};
  for (const k of __LIMITS__) if (gl[k] !== undefined) {
    const v = gl.getParameter(gl[k]); L[k] = (v && v.length !== undefined) ? Array.from(v) : v; }
  gl.getError();
  const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
  const size = gl.getParameter(gl.MAX_TEXTURE_SIZE) * 2;
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, size, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  const tooBig = gl.getError();
  const prog = gl.createProgram(), shaders = [];
  for (const [type, src] of [[gl.VERTEX_SHADER, 'attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }'],
      [gl.FRAGMENT_SHADER, 'precision mediump float; void main() { '
        + 'gl_FragColor = vec4(float(gl_MaxTextureImageUnits) / 255.0, 0.0, 0.0, 1.0); }']]) {
    const sh = gl.createShader(type); gl.shaderSource(sh, src); gl.compileShader(sh); gl.attachShader(prog, sh);
    shaders.push(sh); }
  gl.linkProgram(prog); gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  const px = new Uint8Array(4); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
  const dbg = gl.getExtension('WEBGL_debug_shaders');
  out[kind] = {ext: gl.getSupportedExtensions(), srgb: !!gl.getExtension('EXT_sRGB'), P, L, tooBig,
               INVALID_VALUE: gl.INVALID_VALUE, units: px[0],
               translated: dbg ? dbg.getTranslatedShaderSource(shaders[1]) : null,
               again: dbg ? dbg.getTranslatedShaderSource(shaders[1]) : null};
}
out.offscreen2 = !!new OffscreenCanvas(1, 1).getContext('webgl2');
return JSON.stringify(out);
"""


def page(env: dict | None = None, **kw) -> dict:
    script = PAGE.replace("__LIMITS__", json.dumps(sorted({"MAX_TEXTURE_SIZE", "MAX_VIEWPORT_DIMS",
                                                            *WEBKIT_CLAMPABLE_LIMITS})))  # fmt: skip
    return json.loads(webkit.run(env or {}, "about:blank", action="call_async", script=script, timeout_ms=60000,
                                 **kw)["result"])  # fmt: skip


def test_extensions_webgl2_and_limits_are_the_devices():
    """0018: the allow-lists hold on WebGL 1 and 2 (a name off the list is null and unlisted), the lowered limits are
    reported, enforced and in the shader built-ins, a higher device value stays the host's, MAX_ELEMENTS_* hints take
    the device's value; WebGL 2 off is null everywhere."""
    needs("webgl_caps")
    stock = page()
    host1, host2 = stock["webgl"]["ext"], stock["webgl2"]["ext"]
    allow1 = [*[e for e in host1 if e != "EXT_sRGB"][:10], "WEBGL_compressed_texture_pvrtc"]  # one the host may lack
    allow2 = host2[:5]
    units = min(8, stock["webgl"]["L"]["MAX_TEXTURE_IMAGE_UNITS"])
    above = stock["webgl2"]["L"]["MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS"] * 2
    limits = {"MAX_TEXTURE_SIZE": 4096, "MAX_TEXTURE_IMAGE_UNITS": units, "MAX_VARYING_VECTORS": 15,
              "MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS": above, "MAX_ELEMENTS_VERTICES": 2147483647,
              "MIN_PROGRAM_TEXEL_OFFSET": -8}  # fmt: skip
    got = page({"webgl_caps": {"ext1": allow1, "ext2": allow2, "limits": limits}})
    assert got["webgl"]["ext"] == [e for e in host1 if e in allow1]  # WebKit's own order, only the device's
    assert got["webgl2"]["ext"] == [e for e in host2 if e in allow2]
    assert got["webgl"]["srgb"] is False and stock["webgl"]["srgb"] is True  # EXT_sRGB: off the list, null
    for kind in ("webgl", "webgl2"):
        lim = got[kind]["L"]
        assert (lim["MAX_TEXTURE_SIZE"], lim["MAX_TEXTURE_IMAGE_UNITS"], lim["MAX_VARYING_VECTORS"]) == (4096, units, 15)
        assert got[kind]["tooBig"] == got[kind]["INVALID_VALUE"]  # enforced by ANGLE at the lowered size
        assert got[kind]["units"] == units  # gl_MaxTextureImageUnits: the shader compiler's built-in follows
        assert stock[kind]["units"] == stock[kind]["L"]["MAX_TEXTURE_IMAGE_UNITS"]  # the control: the host's
    lim2, host_lim2 = got["webgl2"]["L"], stock["webgl2"]["L"]
    feedback = "MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS"
    assert lim2[feedback] == host_lim2[feedback]  # a device value above the host's: never raised
    assert lim2["MAX_ELEMENTS_VERTICES"] == 2147483647
    assert lim2["MIN_PROGRAM_TEXEL_OFFSET"] == max(-8, host_lim2["MIN_PROGRAM_TEXEL_OFFSET"])
    # Offscreen WebGL uses the same opt-in in both runs.
    needs("webgl_workers")
    assert page(webgl={"workers": True})["offscreen2"] is True
    off = page({"webgl_caps": {"webgl2": False}}, webgl={"workers": True})
    assert (off["webgl2"], off["offscreen2"]) == (None, False) and off["webgl"] is not None


def test_shader_precision_is_the_devices():
    """0018: getShaderPrecisionFormat reports the captured formats (an Apple GPU's highp everywhere), on WebGL 1 and 2;
    without the parameter the host's (llvmpipe's mediump: 15, 15, 10)."""
    needs("webgl_caps")
    apple = {k: [127, 127, 23] if k.endswith("FLOAT") else [31, 30, 0] for k in webkit.PRECISIONS}
    stock = page()
    got = page(webgl={"precision": apple})
    for kind in ("webgl", "webgl2"):
        assert got[kind]["P"] == apple, got[kind]["P"]
    if not webkit.WINDOWS:  # ANGLE's D3D11 backend (the Windows port) reports highp everywhere, as an Apple GPU
        assert stock["webgl"]["P"] != apple  # the control: this host's own formats differ


def intact_source(src: str | None, whole: str = "main") -> bool:
    """A whole translated source: printable text with its main function (`whole`: what a whole one has), not freed
    memory's bytes (glibc writes its free-list pointers over a freed buffer's first bytes)."""
    return bool(src) and all(c in "\t\r\n" or " " <= c <= "~" for c in src) and whole in src


def test_translated_source_is_metal_and_rendering_stays():
    """0019: WEBGL_debug_shaders' source is ANGLE's MSL (Safari's ANGLE Metal backend) with the parameter, the
    backend's own without (0071's Vulkan: ANGLE's SPIR-V words; else GL's GLSL, D3D11's HLSL): the stock source whole
    and the same on a second call (0019's stock path hands back the backend's source by value, never a reference to a
    destroyed string); the shader still renders the same pixel through the backend."""
    needs("webgl_msl")
    stock, got = page(), page(webgl={"translated_source": "msl"})
    for kind in ("webgl", "webgl2"):
        src = got[kind]["translated"]
        assert src and "metal_stdlib" in src and "fragment" in src, src[:400]
        assert intact_source(src) and got[kind]["again"] == src  # translated once per compile, then kept
        glsl = stock[kind]["translated"]
        own = ("0x07230203" if "webgl_swiftshader" in webkit.features()  # SPIR-V's magic number, ANGLE's Vulkan
               else "HLSL" if webkit.WINDOWS else "void main")  # the port's ANGLE backend: D3D11's HLSL, GL's GLSL
        assert intact_source(glsl, own) and "metal_stdlib" not in glsl, (glsl or "")[:400]
        assert stock[kind]["again"] == glsl
        assert got[kind]["units"] == stock[kind]["units"]  # rendering kept the backend's program


# WEBGL_depth_texture's surface: a depth and a depth-stencil texture at level 0, a framebuffer with the depth one, and
# a pixel upload, which the extension refuses.
DEPTH = r"""
const gl = document.createElement('canvas').getContext('webgl'), ext = gl.getExtension('WEBGL_depth_texture');
const out = {listed: gl.getSupportedExtensions().includes('WEBGL_depth_texture'), ext: !!ext};
if (ext) {
  const depth = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, depth);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT, 16, 16, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, null);
  out.depth = gl.getError();
  const color = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, color);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 16, 16, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, color, 0);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, depth, 0);
  out.complete = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
  gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_STENCIL, 16, 16, 0, gl.DEPTH_STENCIL, ext.UNSIGNED_INT_24_8_WEBGL, null);
  out.depthStencil = gl.getError();
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT, 1, 1, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_SHORT, new Uint16Array(1));
  out.upload = gl.getError() === gl.INVALID_OPERATION;
}
return JSON.stringify(out);
"""


def test_depth_texture_on_angle_depth_texture():
    """0046: with the device's WebGL 1 allow-list naming WEBGL_depth_texture the extension is there: depth and
    depth-stencil textures, a complete framebuffer with one, a pixel upload refused as the extension says. Without the
    parameter the backend's own answer: on 0071's SwiftShader the extension itself (Vulkan has depth textures); on a
    host's Mesa OpenGL ES none (no GL_OES_depth32), where 0046 offers ANGLE's GL_ANGLE_depth_texture."""
    needs("webgl_caps")
    if "0046-lds-webgl-depth-texture.patch" not in ((webkit.build_info() or {}).get("patches") or []):
        pytest.skip("needs native/webkit/patches/0046-lds-webgl-depth-texture.patch in the LDS WebKitGTK prefix")

    def run(caps=None):
        env = {"webgl_caps": caps} if caps else {}
        return json.loads(webkit.run(env, "about:blank", action="call_async", script=DEPTH, timeout_ms=60000)["result"])

    stock = run()
    got = run({"ext1": ["WEBGL_depth_texture", "OES_texture_float"]})
    assert got == {"listed": True, "ext": True, "depth": 0, "complete": True, "depthStencil": 0, "upload": True}, got
    assert stock["ext"] is ("webgl_swiftshader" in webkit.features()), stock  # the control: the backend's own


def test_device_lab_verify_has_no_webgl_mismatch():
    """The verify of a Safari device on this prefix: each WebGL row the plan applies is APPLIED, or UNSUPPORTED with
    this host's reason (an extension or a limit it lacks), never a MISMATCH."""
    needs("webgl_caps")
    from lds.devicelab import engines
    from lds.devicelab.resolve import HostInfo, resolve
    from lds.devicelab.schemas import LabProfileCreate
    from tests.unit.test_devicelab_engines import PRECISION, iphone_gl

    docs = iphone_gl()
    host = HostInfo("linux", None, True, {"Arial"}, webkit=True, webkit_features=webkit.features())
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": docs["gpu"]}, host)
    rep = engines.webkit_verify(r.env.model_dump(mode="json", exclude_none=True) if r.env else {}, docs, r.rows)
    gl = [x for x in rep["rows"] if x["parameter"].startswith("gpu.webgl")]
    assert gl and not [x for x in gl if x["result"] == "MISMATCH"], gl
    rows = {x["parameter"]: x for x in gl}
    assert rows["gpu.webgl.precision"]["result"] == "APPLIED" and rows["gpu.webgl.precision"]["observed"] == PRECISION


DRAW = r"""
const c = document.createElement('canvas'); c.width = 32; c.height = 32;
const gl = c.getContext('webgl', {preserveDrawingBuffer: true});
gl.clearColor(0.25, 0.5, 0.75, 1); gl.clear(gl.COLOR_BUFFER_BIT);
const px = new Uint8Array(4); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
const dbg = gl.getExtension('WEBGL_debug_renderer_info');
const out = {px: Array.from(px), renderer: dbg && gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL),
             vendor: dbg && gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL), lost: gl.isContextLost()};
await new Promise((r) => setTimeout(r, 6000));
return JSON.stringify(out);
"""


def test_webgl_runs_on_the_prefixs_swiftshader_alone():
    """0071: WebGL is ANGLE's Vulkan backend on the prefix's SwiftShader through the prefix's own Vulkan loader, the
    same on every host: the process that runs it (the GPU process: Windows', macOS' (mac 0020), GTK's with 0072, in
    bubblewrap with the seccomp filter, no_new_privs and its own mount, PID and network namespaces; GTK without 0072: the
    web process) maps lib/swiftshader's driver and the prefix's loader (macOS: Frameworks/), and no Vulkan loader or
    driver of this host (lavapipe, a GPU's, MoltenVK; Windows: System32's loader) and no GPU driver (/dri/, the
    DriverStore); with WebGL in the GPU process the web process, which holds the page, maps no Vulkan loader and no
    SwiftShader at all; the strings name no GPU or GL of the host; a clear reads back exactly. (Mesa's EGL in GTK's web
    process is its compositor's, which draws the page's layers on this host's GL; Metal in the Cocoa GPU process is its
    compositor's and media's: nothing a page reads back.)"""
    needs("webgl_swiftshader")
    import os
    import sys
    import threading
    import time
    import uuid

    import psutil

    from tests.support.procmaps import mapped_paths

    windows, mac = sys.platform == "win32", sys.platform == "darwin"
    mark = uuid.uuid4().hex
    os.environ["LDS_TEST_RUN"] = mark  # inherited by this run's processes only (macOS: as __XPC_LDS_TEST_RUN)
    seen: dict[str, list[str]] = {}
    names = {f"WebKit{kind}Process{'.exe' if windows else ''}": kind for kind in ("Web", "GPU")}
    if mac:
        names = {f"com.apple.WebKit.{name}{dev}": kind for name, kind in (("WebContent", "Web"), ("GPU", "GPU"))
                 for dev in ("", ".Development")}  # a build's services are the Development ones

    def look() -> None:
        time.sleep(4)  # WebGL drawn, the page waiting
        for proc in psutil.process_iter(["name"]):
            try:
                if proc.info["name"] in names and proc.environ().get("LDS_TEST_RUN") == mark:
                    kind = names[proc.info["name"]]
                    seen.setdefault(kind, []).extend(mapped_paths(proc))
                    if not (windows or mac) and kind == "GPU":
                        status = open(f"/proc/{proc.pid}/status").read()
                        seen.setdefault("GPU sandbox", []).append(str(("\nSeccomp:\t2\n" in status, "\nNoNewPrivs:\t1\n"
                            in status, sorted(n for n in ("mnt", "pid", "net") if os.readlink(f"/proc/{proc.pid}/ns/{n}")
                                              != os.readlink(f"/proc/self/ns/{n}")))))  # fmt: skip
            except (psutil.Error, OSError):
                pass

    watch = threading.Thread(target=look)
    watch.start()
    try:
        out = json.loads(webkit.run({}, "about:blank", action="call_async", script=DRAW, timeout_ms=60000)["result"])
    finally:
        watch.join()
        os.environ.pop("LDS_TEST_RUN", None)
    assert out["px"] == [64, 128, 191, 255] and not out["lost"], out
    strings = f"{out['vendor']} {out['renderer']}"  # WebKit's masked ones (Apple's), never this host's GPU or GL
    assert not [h for h in ("Intel", "NVIDIA", "AMD", "Radeon", "llvmpipe", "Mesa", "Direct3D", "D3D11") if h in strings]
    remote = windows or mac or "webgl_gpu_process" in webkit.features()
    kind = "GPU" if remote else "Web"
    maps = sorted({m.lower() if windows else m for m in seen.get(kind, [])})
    prefix = str(webkit.prefix()).lower() if windows else str(webkit.prefix())
    if windows:
        ours = [prefix + "\\lib\\swiftshader\\vk_swiftshader.dll", prefix + "\\bin\\vulkan-1.dll"]
    elif mac:
        ours = [prefix + "/Frameworks/swiftshader/libvk_swiftshader.dylib", prefix + "/Frameworks/libvulkan.dylib"]
    else:
        ours = [prefix + "/lib/swiftshader/libvk_swiftshader.so", prefix + "/lib/libvulkan.so.1"]
    vulkan = [m for m in maps if any(w in m.lower() for w in ("vulkan", "swiftshader", "_icd", "lvp", "moltenvk"))]
    for want in ours:
        assert any(m.startswith(want) for m in maps), (want, vulkan)
    assert [m for m in vulkan if not m.startswith(prefix)] == [], vulkan  # no Vulkan of this host
    assert [m for m in maps if "/dri/" in m or "driverstore" in m] == [], maps  # no GPU driver
    if remote:  # nothing of WebGL's beside the page
        page = [m for m in seen.get("Web", []) if any(w in m.lower() for w in ("vulkan", "swiftshader", "_icd"))]
        assert seen.get("Web") and page == [], page
    if remote and not (windows or mac):  # bubblewrap: Linux; Cocoa's GPU process has its sandbox profile
        assert seen["GPU sandbox"] and set(seen["GPU sandbox"]) == {str((True, True, ["mnt", "net", "pid"]))}, seen
