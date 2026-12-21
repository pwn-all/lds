"""R5/R6 with the LDS Chromium and real profiles (API, runtime, control evaluate): the registration probe on this
machine, WebGL auto on a machine without a GPU (SwiftShader through stock switches) and GPU identity masked as the
generalised bucket as a page reads it: strings, WebGL limits and extensions lowered to the bucket's, the same in every
profile, and never SwiftShader's string. A GPU host is simulated by recording its baseline: the profile then runs
explicitly headless, where Chromium renders WebGL on SwiftShader by itself, so the bucket's values reach WebGL
without the auto switches."""

import sys

import pytest

from lds.models.orm import Profile
from lds.runtime.browser import gpu
from lds.runtime.browser.manager import display_available
from tests.integration.test_profile_noise_lds import NATIVE, call, cmdline, features, settings, sites, start
from tests.unit.test_gpu_buckets import AMPERE, NO_GPU

pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif("webgl_identity" not in features(), reason="this build lacks webgl_identity"),
]
__all__ = ["settings", "sites"]  # fixtures of test_profile_noise_lds: the build and the loopback page

PAGE = r"""(() => {
  const L = ['MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE', 'MAX_VIEWPORT_DIMS',
             'MAX_3D_TEXTURE_SIZE', 'MAX_ARRAY_TEXTURE_LAYERS'];
  const read = (kind) => {
    const gl = document.createElement('canvas').getContext(kind);
    if (!gl) return null;
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    const limits = {};
    for (const n of L) if (gl[n] !== undefined) { const v = gl.getParameter(gl[n]); limits[n] = v.length ? v[0] : v; }
    return {dbg: !!dbg, ext: gl.getSupportedExtensions(), limits,
            unmasked: dbg ? [gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL), gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)]
                          : null};
  };
  const gl1 = read('webgl');
  return gl1 && {...gl1, shaders: gl1.ext.includes('WEBGL_debug_shaders'), webgl2: read('webgl2'),
                 caveat: !!document.createElement('canvas').getContext('webgl', {failIfMajorPerformanceCaveat: true})};
})()"""


@pytest.fixture(autouse=True)
def _need_chromium():
    from tests.conftest import chromium_or_skip

    chromium_or_skip()


async def test_the_registration_probe_reads_what_a_headed_profile_gets():
    seen = await gpu.probe(NATIVE, display_available())
    assert seen is not None, "the probe page did not report"
    renderer = seen["gpu.unmasked_renderer"]
    assert "gpu.unusable" not in seen, seen["gpu.unusable"]  # its GPU samples textures (the build's or a driver's bug)
    assert seen["gpu.hardware"] == (bool(renderer) and not gpu.is_software(renderer)), seen
    print("this machine:", seen)


async def page(api, container, sites, pid):
    await start(api, pid)
    nav = await call(container, pid, "navigate", url=sites[0])
    assert nav["ok"], nav
    seen = await call(container, pid, "evaluate", expression=PAGE)
    line = await cmdline(container, pid)
    await api.post(f"/profiles/{pid}/stop")
    return seen, line


def lowered_to(seen, bucket):
    """Every value the page reads is within the bucket's: extensions in its allow-list, limits at most its."""
    caps = gpu.bucket_caps(bucket)
    want = caps.limits
    for ctx, allowed in ((seen, caps.ext1), (seen["webgl2"], caps.ext2)):
        assert set(ctx["ext"]) <= set(allowed), set(ctx["ext"]) - set(allowed)
        assert all(v <= want.get(k, v) for k, v in ctx["limits"].items()), (ctx["limits"], want)


async def test_new_profiles_get_webgl_and_a_generalised_gpu_on_this_machine(api, container, sites):
    build = await container.browsers.resolve_build(Profile())
    t = gpu.table()
    # no GPU renders WebGL here: WebGL auto is SwiftShader, and pages read the software bucket (a Windows host's
    # profiles Windows' Direct3D 11 one), not SwiftShader
    container.browsers.gpu.update(build.id, NO_GPU)
    soft = gpu.bucket_for("swiftshader", NO_GPU, gpu.host_os())[0]
    got = []
    for name in ("new", "other"):  # every new-profile default
        p = (await api.post("/profiles", json={"name": name})).json()
        assert p["environment"]["webgl"] == "auto" and p["environment"]["webgl_identity"] == {"mode": "masked"}
        seen, line = await page(api, container, sites, p["id"])
        assert "--use-angle=swiftshader" in line and "--enable-unsafe-swiftshader" in line, line
        assert "--lds-webgl-identity" in line and "--lds-webgl-caps" in line, line  # cmdline or switches file
        assert seen and seen["dbg"] and seen["unmasked"] == soft["strings"], seen
        assert seen["shaders"] == ("webgl_identity_debug_shaders" in features()), seen
        assert seen["caveat"], "failIfMajorPerformanceCaveat fails: the page can tell software rendering"
        lowered_to(seen, soft)
        # lowered, not just reported: SwiftShader offers ETC/ASTC, the bucket does not; its Intel GPU's 16384 is real
        # with SwiftShader's raised limits (patch 0023), else SwiftShader's own 8192 (cube maps 16384) stays
        if gpu.host_os() != "macos":  # the Apple bucket of a Mac's profiles has an Apple GPU's ETC and ASTC
            assert not any("_etc" in e or "_astc" in e for e in seen["ext"] + seen["webgl2"]["ext"]), seen["ext"]
        size = 16384 if "swiftshader_limits" in features() else 8192
        assert seen["limits"]["MAX_CUBE_MAP_TEXTURE_SIZE"] == 16384 and seen["limits"]["MAX_TEXTURE_SIZE"] == size, seen
        assert ("--lds-swiftshader=limits" in line) == ("swiftshader_limits" in features()), line
        got.append(seen)
    assert got[0] == got[1]  # the same values in every profile of the bucket

    # a Windows identity reads Windows' Direct3D 11 bucket (Intel UHD 770 on D3D11, HLSL), an Android one its
    # phone's (Mali-G715 on ANGLE Vulkan), never this machine's Linux Mesa string
    for name, env, os_name in (
        ("win", {"platform": "Win32", "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, "windows"),
        ("android", {"user_agent": "Mozilla/5.0 (Linux; Android 16; Pixel 9a)"}, "android"),
    ):
        o = (await api.post("/profiles", json={"name": name, "environment": env})).json()
        seen, line = await page(api, container, sites, o["id"])
        want = (t["windows"][0] if os_name == "windows" else t[os_name])["strings"]
        assert seen and seen["dbg"] and seen["unmasked"] == want and "Mesa" not in seen["unmasked"][1], (name, seen)
        if os_name == "windows" and "angle_shader_output" in features():
            assert "--lds-angle-shader-output=hlsl:intel" in line, line

    # GPU identity host on SwiftShader: honest, nothing reported in its place
    h = (await api.post("/profiles", json={"name": "host", "environment": {"webgl_identity": None}})).json()
    seen, line = await page(api, container, sites, h["id"])
    assert "--lds-webgl-identity" not in line and "SwiftShader" in seen["unmasked"][1], seen

    # a machine with an NVIDIA Ampere GPU on ANGLE OpenGL: pages read the Ampere bucket's representative
    if gpu.host_os() != "linux":  # AMPERE is a Linux machine's ANGLE OpenGL baseline: another OS's GPU differs
        pytest.skip("the host GPU part needs a Linux host")
    container.browsers.gpu.update(build.id, AMPERE)
    bucket = gpu.bucket_for("gpu", AMPERE)[0]
    q = (await api.post("/profiles", json={"name": "gpu", "environment": {"headless": True}})).json()
    await start(api, q["id"])
    rep = (await api.post(f"/profiles/{q['id']}/diagnostics")).json()
    assert rep["analysis"]["checks"]["webgl_identity"]["result"] == "match", rep["analysis"]["checks"]
    await api.post(f"/profiles/{q['id']}/stop")
    seen, line = await page(api, container, sites, q["id"])
    assert "--use-angle=swiftshader" not in line and "--lds-webgl-identity" in line, line  # the GPU's (simulated)
    assert seen and seen["dbg"] and seen["unmasked"] == bucket["strings"], seen
    lowered_to(seen, bucket)


# A 1x1 red texture sampled by a shader (WebGL 1's texture2D, WebGL 2's texelFetch) and read back: RGBA bytes each
TEXTURE = r"""(() => {
  const sample = (kind, fs) => {
    const c = document.createElement('canvas'); c.width = c.height = 4;
    const gl = c.getContext(kind, {antialias: false});
    if (!gl) return null;
    const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); return o; };
    const p = gl.createProgram();
    const v = kind === 'webgl2' ? '#version 300 es\nin vec2 a;' : 'attribute vec2 a;';
    gl.attachShader(p, sh(gl.VERTEX_SHADER, v + ' void main() { gl_Position = vec4(a, 0.0, 1.0); }'));
    gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs)); gl.bindAttribLocation(p, 0, 'a'); gl.linkProgram(p);
    gl.useProgram(p); gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([255, 0, 0, 255]));
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    const px = new Uint8Array(4); gl.readPixels(1, 1, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    return Array.from(px);
  };
  return {webgl: sample('webgl', 'precision mediump float; uniform sampler2D t; ' +
                                 'void main() { gl_FragColor = texture2D(t, vec2(0.5)); }'),
          webgl2: sample('webgl2', '#version 300 es\nprecision mediump float; uniform sampler2D t; out vec4 o; ' +
                                   'void main() { o = texelFetch(t, ivec2(0), 0); }')};
})()"""


@pytest.mark.skipif(sys.platform != "darwin", reason="ANGLE on the Mac's own GPU (Metal)")
async def test_webgl_on_the_macs_gpu_samples_its_textures(api, container, sites):
    """Build 26 (mac-0026): ANGLE's Metal backend bound no WebGL texture or sampler, so every texture sampled
    0,0,0,0 on this Mac's GPU, while the registration probe called it a GPU and WebGL auto (Device Lab's too) ran on
    it. The probe now draws a sampled texture (gpu.NO_SAMPLING); here it must find this Mac's GPU usable, and a profile
    on it reads its textures."""
    seen = await gpu.probe(NATIVE, display_available())
    assert seen, "the probe page did not report"
    renderer = seen["gpu.unmasked_renderer"]
    if not renderer or gpu.is_software(renderer):
        pytest.skip(f"no GPU renders WebGL on this Mac ({renderer})")
    assert seen["gpu.hardware"] and "gpu.unusable" not in seen, seen
    build = await container.browsers.resolve_build(Profile())
    container.browsers.gpu.update(build.id, seen)
    p = (await api.post("/profiles", json={"name": "gpu", "environment": {"headless": True}})).json()
    await start(api, p["id"])
    nav = await call(container, p["id"], "navigate", url=sites[0])
    assert nav["ok"], nav
    got = await call(container, p["id"], "evaluate", expression=TEXTURE)
    line = await cmdline(container, p["id"])
    await api.post(f"/profiles/{p['id']}/stop")
    assert "--use-angle=swiftshader" not in line, line  # WebGL auto on this Mac's GPU
    assert got == {"webgl": [255, 0, 0, 255], "webgl2": [255, 0, 0, 255]}, got
