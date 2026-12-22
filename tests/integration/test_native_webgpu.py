"""LDS-patched Chromium, in the real browser on LDS's software mode
(--use-angle=swiftshader --enable-unsafe-swiftshader, as on a host without a GPU, where stock Chromium on Linux offers
no WebGPU adapter: the GPU process's WebGPU status is Software and the fallback adapter needs --enable-unsafe-webgpu).

Patch 0028 (features webgpu_software, webgpu_caps): --lds-webgpu-software (with the stock
--use-webgpu-adapter=swiftshader) gives SwiftShader's Vulkan adapter at the safe level: no chromium-experimental
features, a working device in pages and workers (compute and a canvas). --lds-webgpu-caps=<base64 JSON> shapes it as
the device's: GPUAdapter.features only the allow-list's (requestDevice refuses the others with a TypeError), the limits
lowered in Dawn (reported, refused above with an OperationError, enforced on the device), getPreferredCanvasFormat(),
isFallbackAdapter false and no fallback adapter; the swap buffers of a canvas keep the build's format. Patch 0029
(feature swiftshader_webgpu_limits): with --lds-swiftshader=limits SwiftShader shows WebGPU's highest tiers (1024
compute invocations, 48 sampled textures, 16 storage buffers, 30 vertex attributes, 10 + 8 dynamic buffers), so the
Pixel 9a's limits apply including the two buffer sizes with patch 0183. Also measures gpu_buckets.json's swiftshader_webgpu references. Launched directly
with Playwright on http://localhost (WebGPU needs a secure context). Runs as a regular user (sandbox).
"""

import base64
import json
import math
import os
import struct
import sys

import pytest

from lds.devicelab.engines import WEBGPU_PROBE
from lds.runtime.browser import gpu
from tests.conftest import chrome_refuses, chromium_or_skip
from tests.integration.test_native_swiftshader import NATIVE, SOFTWARE, _features
from tests.unit.test_webgpu_device import PIXEL_FEATURES, PIXEL_LIMITS, UNAVAILABLE_ON_SWIFTSHADER

pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not {"webgpu_software", "webgpu_caps"} <= set(_features()),
        reason="no LDS Chromium build with webgpu_software and webgpu_caps (patch 0028)",
    ),
]
raised = pytest.mark.skipif(
    "swiftshader_webgpu_limits" not in _features(), reason="no LDS Chromium build with swiftshader_webgpu_limits"
)
needs_f16 = pytest.mark.skipif(  # patch 0054, written: skipped until the build has it
    "swiftshader_shader_f16" not in _features(), reason="no LDS Chromium build with swiftshader_shader_f16"
)
needs_primitive_index = pytest.mark.skipif(  # patch 0055, written
    "swiftshader_primitive_index" not in _features(), reason="no LDS Chromium build with swiftshader_primitive_index"
)
# getPreferredCanvasFormat() of the build itself (Blink: rgba8unorm on Android and Linux, bgra8unorm elsewhere)
OWN_FORMAT = "rgba8unorm" if sys.platform.startswith("linux") else "bgra8unorm"
SOFT_WEBGPU = [
    "--lds-webgpu-software",
    "--use-webgpu-adapter=swiftshader",
    # a build without patch 0028's GL texture for the canvas (webgpu_canvas_gl) shares it over Vulkan (emulation)
    *([] if "webgpu_canvas_gl" in _features() else ["--enable-features=Vulkan", "--use-vulkan=swiftshader"]),
]

# The adapter in the page or a dedicated worker; a device's work: a compute shader with a workgroup barrier over
# `size` invocations, the limits a device can be asked for, what requestDevice refuses, a canvas drawn and read back.
PROBE = r"""async ({ size, worker }) => {
  const body = async (size) => {
    const out = {};
    const gpu = (self.navigator || navigator).gpu;
    if (!gpu) return { error: 'no navigator.gpu' };
    out.canvas_format = gpu.getPreferredCanvasFormat();
    const a = await gpu.requestAdapter();
    out.fallback_adapter = (await gpu.requestAdapter({ forceFallbackAdapter: true })) !== null;
    if (!a) return { ...out, adapter: null };
    out.features = [...a.features].sort();
    out.limits = {};
    for (const k in a.limits) if (typeof a.limits[k] === 'number') out.limits[k] = a.limits[k];
    out.info = { vendor: a.info.vendor, architecture: a.info.architecture, fallback: a.info.isFallbackAdapter,
                 subgroups: [a.info.subgroupMinSize, a.info.subgroupMaxSize] };
    const refused = async (desc) => {
      try { await (await gpu.requestAdapter()).requestDevice(desc); return null; } catch (e) { return e.name; }
    };
    out.above = await refused({ requiredLimits: { maxTextureDimension2D: a.limits.maxTextureDimension2D + 1 } });
    out.hidden = await refused({ requiredFeatures: ['texture-compression-bc'] });
    const d = await a.requestDevice({ requiredLimits: { maxTextureDimension2D: a.limits.maxTextureDimension2D,
      maxComputeInvocationsPerWorkgroup: a.limits.maxComputeInvocationsPerWorkgroup,
      maxComputeWorkgroupSizeX: a.limits.maxComputeWorkgroupSizeX } });
    out.device_limit = d.limits.maxTextureDimension2D;
    d.pushErrorScope('validation');
    d.createTexture({ size: [a.limits.maxTextureDimension2D + 1, 1], format: 'rgba8unorm', usage: GPUTextureUsage.TEXTURE_BINDING });
    out.enforced = (await d.popErrorScope()) !== null;
    // compute: out[i] = i + the sum of a workgroup's ids, through workgroup memory and a barrier
    const wg = Math.min(size, d.limits.maxComputeInvocationsPerWorkgroup);
    const m = d.createShaderModule({ code: `
      @group(0) @binding(0) var<storage, read_write> o: array<u32>;
      var<workgroup> s: array<u32, ${wg}>;
      @compute @workgroup_size(${wg}) fn main(@builtin(local_invocation_index) i: u32) {
        s[i] = i; workgroupBarrier();
        var t = 0u; for (var k = 0u; k < ${wg}u; k++) { t += s[k]; }
        o[i] = i + t;
      }` });
    const p = d.createComputePipeline({ layout: 'auto', compute: { module: m, entryPoint: 'main' } });
    const buf = d.createBuffer({ size: wg * 4, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC });
    const read = d.createBuffer({ size: wg * 4, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST });
    const e = d.createCommandEncoder(); const pass = e.beginComputePass();
    pass.setPipeline(p); pass.setBindGroup(0, d.createBindGroup({ layout: p.getBindGroupLayout(0),
      entries: [{ binding: 0, resource: { buffer: buf } }] })); pass.dispatchWorkgroups(1); pass.end();
    e.copyBufferToBuffer(buf, 0, read, 0, wg * 4); d.queue.submit([e.finish()]);
    await read.mapAsync(GPUMapMode.READ);
    const got = new Uint32Array(read.getMappedRange()); const sum = wg * (wg - 1) / 2;
    out.compute = { invocations: wg, ok: got.every((v, i) => v === i + sum) };
    return out;
  };
  if (!worker) return body(size);
  const src = `onmessage = async (e) => { try { postMessage(await (${body.toString()})(e.data)); }
                                         catch (x) { postMessage({ error: String(x) }); } };`;
  const w = new Worker(URL.createObjectURL(new Blob([src], { type: 'text/javascript' })));
  return new Promise((r) => { w.onmessage = (e) => r(e.data); w.postMessage(size); });
}"""

# A WebGPU canvas cleared to a colour, copied into a 2D canvas: Chromium's readback path for a CPU adapter. Then the
# canvas's texture is destroyed, which copies a canvas whose format the swap buffers lack into them (and warns).
CANVAS = r"""async () => {
  const gpu = navigator.gpu, a = await gpu.requestAdapter(), d = await a.requestDevice();
  const c = document.createElement('canvas'); c.width = c.height = 4;
  const ctx = c.getContext('webgpu'); ctx.configure({ device: d, format: gpu.getPreferredCanvasFormat() });
  const e = d.createCommandEncoder();
  e.beginRenderPass({ colorAttachments: [{ view: ctx.getCurrentTexture().createView(), loadOp: 'clear',
    storeOp: 'store', clearValue: { r: 1, g: 0.5, b: 0.25, a: 1 } }] }).end();
  d.queue.submit([e.finish()]);  // read in the same task, while the canvas's texture is current
  const o = document.createElement('canvas'); o.width = o.height = 4; const g = o.getContext('2d');
  g.drawImage(c, 0, 0); const px = Array.from(g.getImageData(1, 1, 1, 1).data);
  ctx.getCurrentTexture().destroy();
  return { px, preferred: gpu.getPreferredCanvasFormat() };
}"""

# Limits Dawn lowers (between WebGPU's default and SwiftShader's stock 10, 32768 and 1 GiB): reported, refused above
# by requestDevice, enforced on a device that asks for all of them; the in-stage limits follow the per-stage one.
LOWERED = r"""async () => {
  const gpu = navigator.gpu, a = await gpu.requestAdapter();
  const names = ['maxStorageBuffersPerShaderStage', 'maxStorageBuffersInFragmentStage',
                 'maxStorageBuffersInVertexStage', 'maxComputeWorkgroupStorageSize', 'maxBufferSize',
                 'maxStorageBufferBindingSize'];
  const out = { limits: Object.fromEntries(names.map((k) => [k, a.limits[k]])) };
  const refused = async (requiredLimits) => {
    try { await (await gpu.requestAdapter()).requestDevice({ requiredLimits }); return null; } catch (e) { return e.name; }
  };
  out.above = await refused({ maxBufferSize: 268435457 });
  out.in_stage_above = await refused({ maxStorageBuffersInFragmentStage: 9 });
  const all = {};
  for (const k in a.limits) if (typeof a.limits[k] === 'number') all[k] = a.limits[k];
  const d = await a.requestDevice({ requiredLimits: all });
  d.pushErrorScope('validation');
  d.createBuffer({ size: 268435457, usage: GPUBufferUsage.STORAGE });
  out.enforced = (await d.popErrorScope()) !== null;
  return out;
}"""


# Patch 0054: WGSL `enable f16;` on SwiftShader. Per pair of binary16 inputs (bits) x, y: x + y, x * y, x / y,
# sqrt(|x|), (x + y) - x (rounded after each step, not at the store) and f16(c) of an f32 input; bitcast<u32> of
# vec2<f16>(x, y) and f32(x); a uniform struct (f16 at 0, vec3<f16> at 8) and vec3<f16> + f16 storage structs.
# Each invocation is its own workgroup, so neighbouring halves are stored by different threads.
F16 = r"""async ({ a, b, c, u }) => {
  const gpu = navigator.gpu, ad = await gpu.requestAdapter();
  const out = { features: [...ad.features].filter((f) => f === 'shader-f16' || f === 'primitive-index').sort() };
  if (!ad.features.has('shader-f16')) return out;
  const d = await ad.requestDevice({ requiredFeatures: ['shader-f16'] });
  const n = a.length;
  const code = `enable f16;
    struct U { s: f16, v: vec3<f16> }
    struct V { p: vec3<f16>, q: f16 }
    @group(0) @binding(0) var<storage, read> a: array<f16>;
    @group(0) @binding(1) var<storage, read> b: array<f16>;
    @group(0) @binding(2) var<storage, read> c: array<f32>;
    @group(0) @binding(3) var<storage, read_write> o: array<f16>;
    @group(0) @binding(4) var<storage, read_write> w: array<u32>;
    @group(0) @binding(5) var<storage, read_write> t: array<V>;
    @group(0) @binding(6) var<uniform> u: U;
    @compute @workgroup_size(1) fn main(@builtin(global_invocation_id) id: vec3u) {
      let i = id.x; let x = a[i]; let y = b[i];
      o[6u * i] = x + y; o[6u * i + 1u] = x * y; o[6u * i + 2u] = x / y;
      o[6u * i + 3u] = sqrt(abs(x)); o[6u * i + 4u] = (x + y) - x; o[6u * i + 5u] = f16(c[i]);
      w[2u * i] = bitcast<u32>(vec2<f16>(x, y)); w[2u * i + 1u] = bitcast<u32>(f32(x));
      if (i == 0u) { t[0].q = u.v.x; t[0].p = vec3<f16>(u.s, u.v.y, u.v.z); t[1].p = bitcast<vec2<f16>>(w[0]).yxy; }
    }`;
  const S = GPUBufferUsage.STORAGE, C = GPUBufferUsage.COPY_SRC;
  const sized = (bytes) => Math.max(16, Math.ceil(bytes / 4) * 4);
  const init = (data, usage) => {
    const g = d.createBuffer({ size: sized(data.byteLength), usage, mappedAtCreation: true });
    new Uint8Array(g.getMappedRange()).set(new Uint8Array(data.buffer)); g.unmap(); return g;
  };
  const O = d.createBuffer({ size: sized(12 * n), usage: S | C }), W = d.createBuffer({ size: sized(8 * n), usage: S | C });
  const T = d.createBuffer({ size: 16, usage: S | C });
  const all = [init(new Uint16Array(a), S), init(new Uint16Array(b), S), init(new Uint32Array(c), S), O, W, T,
               init(new Uint16Array(u), GPUBufferUsage.UNIFORM)];
  const p = d.createComputePipeline({ layout: 'auto', compute: { module: d.createShaderModule({ code }), entryPoint: 'main' } });
  const e = d.createCommandEncoder(); const pass = e.beginComputePass();
  pass.setPipeline(p); pass.setBindGroup(0, d.createBindGroup({ layout: p.getBindGroupLayout(0),
    entries: all.map((g, i) => ({ binding: i, resource: { buffer: g } })) }));
  pass.dispatchWorkgroups(n); pass.end();
  const reads = [O, W, T].map((g) => {
    const r = d.createBuffer({ size: g.size, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST });
    e.copyBufferToBuffer(g, 0, r, 0, g.size); return r;
  });
  d.queue.submit([e.finish()]);
  await Promise.all(reads.map((r) => r.mapAsync(GPUMapMode.READ)));
  out.o = Array.from(new Uint16Array(reads[0].getMappedRange())).slice(0, 6 * n);
  out.w = Array.from(new Uint32Array(reads[1].getMappedRange())).slice(0, 2 * n);
  out.t = Array.from(new Uint16Array(reads[2].getMappedRange()));
  return out;
}"""

# Patch 0055: @builtin(primitive_index) in a fragment shader. Two triangles split an 8x8 target along its diagonal;
# red = (index + 1) * 50: the red of the bottom-left and top-right pixels for one draw of both, a draw of the second
# alone (index 0 of its draw) and two instances of it (each instance starts at 0).
PRIMITIVE = r"""async () => {
  const gpu = navigator.gpu, ad = await gpu.requestAdapter();
  const out = { has: ad.features.has('primitive-index') };
  if (!out.has) return out;
  const d = await ad.requestDevice({ requiredFeatures: ['primitive-index'] });
  const m = d.createShaderModule({ code: `enable primitive_index;
    @vertex fn vs(@builtin(vertex_index) i: u32) -> @builtin(position) vec4f {
      var p = array<vec2f, 6>(vec2f(-1, -1), vec2f(1, -1), vec2f(-1, 1), vec2f(1, -1), vec2f(1, 1), vec2f(-1, 1));
      return vec4f(p[i], 0, 1);
    }
    @fragment fn fs(@builtin(primitive_index) k: u32) -> @location(0) vec4f {
      return vec4f(f32(k + 1u) * 50.0 / 255.0, 0, 0, 1);
    }` });
  const p = d.createRenderPipeline({ layout: 'auto', vertex: { module: m, entryPoint: 'vs' },
    fragment: { module: m, entryPoint: 'fs', targets: [{ format: 'rgba8unorm' }] } });
  const red = async (draw) => {
    const tex = d.createTexture({ size: [8, 8], format: 'rgba8unorm',
                                  usage: GPUTextureUsage.RENDER_ATTACHMENT | GPUTextureUsage.COPY_SRC });
    const e = d.createCommandEncoder();
    const pass = e.beginRenderPass({ colorAttachments: [{ view: tex.createView(), loadOp: 'clear', storeOp: 'store',
                                                          clearValue: [0, 0, 0, 1] }] });
    pass.setPipeline(p); draw(pass); pass.end();
    const r = d.createBuffer({ size: 256 * 8, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST });
    e.copyTextureToBuffer({ texture: tex }, { buffer: r, bytesPerRow: 256 }, [8, 8]);
    d.queue.submit([e.finish()]); await r.mapAsync(GPUMapMode.READ);
    const px = new Uint8Array(r.getMappedRange());
    return [px[7 * 256], px[7 * 4]];
  };
  out.both = await red((pass) => pass.draw(6));
  out.second = await red((pass) => pass.draw(3, 1, 3));
  out.instances = await red((pass) => pass.draw(3, 2, 3));
  return out;
}"""


def half(v: float) -> int:
    """The binary16 bits of `v` rounded to nearest, ties to even (65520 and above: infinity)."""
    if abs(v) >= 65520:
        return 0x7C00 | (0x8000 if v < 0 else 0)
    return struct.unpack("<H", struct.pack("<e", v))[0]


def value(h: int) -> float:
    return struct.unpack("<e", struct.pack("<H", h))[0]


async def run(expression: str, *args: str, arg: dict | None = None, env: dict[str, str] | None = None,
              console: list[str] | None = None) -> dict:  # fmt: skip
    """`expression` in a page; `console` collects the page's console messages (Blink's warnings among them)."""
    from playwright.async_api import async_playwright

    chromium_or_skip()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=[*SOFTWARE, *args],
                                           env={**os.environ, **(env or {})})  # fmt: skip
        try:
            page = await browser.new_page()
            if console is not None:
                page.on("console", lambda m: console.append(m.text))
            await page.route("http://localhost/**", lambda r: r.fulfill(body="<!doctype html>", content_type="text/html"))
            await page.goto("http://localhost/")  # a secure context
            got = await page.evaluate(expression, arg)
            await page.evaluate("0")  # the messages logged before the result have arrived
            return got
        finally:
            await browser.close()


def caps(**doc) -> str:
    return "--lds-webgpu-caps=" + base64.b64encode(json.dumps(doc).encode()).decode()


async def test_without_the_switch_this_host_has_no_adapter():
    got = await run(PROBE, arg={"size": 64, "worker": False})
    assert got.get("adapter", "") is None and got["fallback_adapter"] is False, got  # stock Chromium, no GPU


@pytest.mark.parametrize("worker", [False, True])
async def test_software_gives_swiftshaders_adapter_at_the_safe_level(worker):
    got = await run(PROBE, *SOFT_WEBGPU, arg={"size": 256, "worker": worker})
    assert "error" not in got, got
    ref = gpu.swiftshader_webgpu()  # gpu_buckets.json: measured at the safe level
    assert got["features"] == ref["webgpu.features"] and not [f for f in got["features"] if "experimental" in f]
    assert got["limits"] == ref["webgpu.limits"], got["limits"]
    assert got["info"] == {"vendor": "google", "architecture": "swiftshader", "fallback": True, "subgroups": [4, 4]}
    assert got["fallback_adapter"] is True  # SwiftShader is the fallback adapter here, and says so
    assert got["canvas_format"] == OWN_FORMAT
    assert got["compute"] == {"invocations": 256, "ok": True}
    assert (got["above"], got["hidden"], got["enforced"]) == ("OperationError", None, True)  # bc is SwiftShader's


@pytest.mark.parametrize("fmt", ["rgba8unorm", "bgra8unorm"])  # Linux's own, and the one Windows and Apple prefer
async def test_a_webgpu_canvas_draws_on_swiftshader(fmt):
    console: list[str] = []
    got = await run(CANVAS, *SOFT_WEBGPU, caps(canvas_format=fmt), console=console)
    px = got["px"]
    assert [abs(a - b) <= 1 for a, b in zip(px, [255, 128, 64, 255], strict=True)] == [True] * 4, px
    assert got["preferred"] == fmt
    # Only pages read the device's format: the swap buffers keep the build's (Linux: rgba8unorm, BGRA breaks
    # Vulkan/GL interop on mesa, anglebug.com/40644739; macOS' compositor: bgra8unorm only), so there a canvas of the
    # other format takes Chromium's copy into them, and Blink's warning about that copy names the format they really
    # have; Windows' compositor takes either.
    copied = [m for m in console if "different format than is preferred" in m]
    copy = fmt != OWN_FORMAT and sys.platform != "win32"
    assert bool(copied) == copy and all(f'("{OWN_FORMAT}")' in m for m in copied), console


@raised
@pytest.mark.parametrize("worker", [False, True])
async def test_the_pixel_9a_on_swiftshader(worker):
    """A Pixel 9a as the Device Lab plans it (tests/unit/test_webgpu_device.py): every feature and limit
    SwiftShader can show, the device's canvas format, a GPU's adapter."""
    missing = set(UNAVAILABLE_ON_SWIFTSHADER) - set(gpu.ext_webgpu_features(_features()))
    allowed = sorted(set(PIXEL_FEATURES) - missing)
    limits = {k: v for k, v in PIXEL_LIMITS.items() if k not in ("maxBufferSize", "maxStorageBufferBindingSize")}
    if "swiftshader_buffers" in _features():
        limits = PIXEL_LIMITS
    modes = "limits,ext" + (",sg16-16" if "swiftshader_subgroups" in _features() else "")
    switches = [*SOFT_WEBGPU, f"--lds-swiftshader={modes}",
                caps(features=allowed, limits=limits, canvas_format="bgra8unorm", fallback=False)]  # fmt: skip
    got = await run(PROBE, *switches, arg={"size": 1024, "worker": worker})
    assert "error" not in got, got
    assert got["features"] == allowed  # dual-source blending and the texture-format tiers: patch 0025's ext mode
    assert {k: got["limits"][k] for k in limits} == limits
    if "swiftshader_buffers" not in _features():
        assert got["limits"]["maxBufferSize"] == got["limits"]["maxStorageBufferBindingSize"] == 1 << 30
    assert got["info"]["fallback"] is False and got["fallback_adapter"] is False
    assert got["info"]["subgroups"] == ([16, 16] if "swiftshader_subgroups" in _features() else [4, 4])
    assert got["canvas_format"] == "bgra8unorm"
    assert (got["above"], got["hidden"], got["enforced"]) == ("OperationError", "TypeError", True)
    assert got["device_limit"] == 16384 and got["compute"] == {"invocations": 1024, "ok": True}


@raised
async def test_the_device_lab_plan_reaches_the_browser():
    """The resolver's plan for the Pixel 9a on this host (no GPU) through the launch's own switches
    (emulation.native_flags): the session's adapter shows exactly the planned features, limits and format."""
    from lds.runtime.browser import emulation
    from tests.unit.test_webgl_device_caps import host, no_gpu, plan
    from tests.unit.test_webgpu_device import pixel9a

    features = _features()
    r, _ = plan(pixel9a(), host(no_gpu(), features), configuration_settings={"webgl": {"identity": "device"}})
    env = r.env.model_copy(update={"webgl": "swiftshader"})  # what gpu.resolve gives WebGL auto without a GPU
    switches = [f for f in emulation.native_flags(env, frozenset(features) & emulation.NATIVE_FEATURES)
                if "webgpu" in f or f.startswith(("--lds-swiftshader=", "--lds-webgl-identity="))]  # fmt: skip
    raster = [f for f in emulation.chromium_flags(env, features) if f.startswith(("--use-vulkan", "--enable-features"))]
    got = await run(PROBE, *switches, *raster, arg={"size": 64, "worker": False})
    caps = r.env.webgpu_caps
    assert got["features"] == caps.features and {k: got["limits"][k] for k in caps.limits} == caps.limits
    assert got["canvas_format"] == caps.canvas_format and got["info"]["fallback"] is False
    assert (got["info"]["vendor"], got["info"]["architecture"]) == ("arm", "valhall")  # the identity's strings


@raised
async def test_swiftshaders_raised_webgpu_limits_are_the_derived_reference():
    got = await run(PROBE, *SOFT_WEBGPU, "--lds-swiftshader=limits,ext", arg={"size": 64, "worker": False})
    ref = gpu.swiftshader_webgpu(_features())  # gpu_buckets.json: swiftshader_webgpu_limits and _ext, derived
    assert got["limits"] == ref["webgpu.limits"], {k: (v, ref["webgpu.limits"].get(k)) for k, v in got["limits"].items()
                                                   if ref["webgpu.limits"].get(k) != v}  # fmt: skip
    assert got["features"] == ref["webgpu.features"]


async def test_limits_only_lower_and_an_inherited_variable_changes_nothing():
    low = caps(limits={"maxTextureDimension2D": 4096, "maxBindGroups": 8, "minUniformBufferOffsetAlignment": 512})
    got = await run(PROBE, *SOFT_WEBGPU, low, arg={"size": 64, "worker": False})
    # below WebGPU's default 8192, above the adapter's 4 and a worse alignment: all ignored by Dawn
    ref = gpu.swiftshader_webgpu()["webgpu.limits"]
    assert {k: got["limits"][k] for k in ("maxTextureDimension2D", "maxBindGroups",
                                          "minUniformBufferOffsetAlignment")} == {
        "maxTextureDimension2D": ref["maxTextureDimension2D"], "maxBindGroups": 4, "minUniformBufferOffsetAlignment": 256}
    # values Dawn would apply (stock 10 and 32768, the defaults 8 and 16384): the GPU process unset the variable
    got = await run(PROBE, *SOFT_WEBGPU, arg={"size": 64, "worker": False},
                    env={"LDS_DAWN_LIMITS": "maxStorageBuffersPerShaderStage=8,maxComputeWorkgroupStorageSize=16384"})  # fmt: skip
    assert got["limits"] == ref
    assert (got["limits"]["maxStorageBuffersPerShaderStage"], got["limits"]["maxComputeWorkgroupStorageSize"]) == (
        10, 32768)  # fmt: skip


async def test_dawn_lowers_limits_between_the_default_and_the_adapters():
    """A limit below SwiftShader's and not below WebGPU's default is lowered: reported, refused above, enforced."""
    low = caps(limits={"maxStorageBuffersPerShaderStage": 8, "maxComputeWorkgroupStorageSize": 16384,
                       "maxBufferSize": 268435456})  # fmt: skip
    got = await run(LOWERED, *SOFT_WEBGPU, low)
    assert got["limits"] == {
        "maxStorageBuffersPerShaderStage": 8, "maxStorageBuffersInFragmentStage": 8,
        "maxStorageBuffersInVertexStage": 8,  # Dawn's NormalizeLimits: an in-stage limit never above the per-stage one
        "maxComputeWorkgroupStorageSize": 16384, "maxBufferSize": 268435456,
        "maxStorageBufferBindingSize": 268435456,  # never above maxBufferSize
    }, got  # fmt: skip
    assert (got["above"], got["in_stage_above"], got["enforced"]) == ("OperationError", "OperationError", True), got


@pytest.mark.parametrize(
    "switch",
    [
        "--lds-webgpu-software=1",
        caps(features=["Shader-F16"]),
        caps(limits={"maxTextureDimension2D": -1}),
        caps(canvas_format="rgba16float"),
        "--lds-webgpu-caps=not-base64!",
    ],
)
def test_a_malformed_switch_stops_the_browser(switch):
    chromium_or_skip()
    assert chrome_refuses(NATIVE, switch)


async def test_device_lab_webgpu_readback_probe_works_on_swiftshader():
    result = await run(
        "async () => {" + WEBGPU_PROBE + "return {readback: webgpuState, canvas: webgpuCanvasState};}", *SOFT_WEBGPU
    )
    assert result == {"readback": "ready", "canvas": "ready"}


@needs_f16
async def test_shader_f16_computes_in_binary16_on_swiftshader():
    """Patch 0054: with --lds-swiftshader=ext SwiftShader's adapter has shader-f16 (stock: not), and WGSL f16 gives
    binary16 results: +, -, *, / and sqrt correctly rounded, ties to even, overflow to infinity, subnormals kept,
    rounded after each operation; f32 to f16 rounded the same way; bitcasts, uniform and vec3<f16> layouts exact."""
    pairs = [(1.0, 2**-11), (1.0, 3 * 2**-11), (65504.0, 16.0), (65504.0, 8.0), (2**-14, -(2**-24)),
             (value(0x2E66), value(0x2E66)), (3.0, 7.0), (2**-24, 0.5), (3 * 2**-24, 0.5), (-2.5, value(0x3555))]  # fmt: skip
    c = [1 + 2**-11, 1 + 3 * 2**-11, 65504.0, 2**-25, 3 * 2**-25, 0.1, -1e-9, 1 / 3, 2**-14, -0.0]
    a, b = [half(x) for x, _ in pairs], [half(y) for _, y in pairs]
    c32 = [struct.unpack("<I", struct.pack("<f", v))[0] for v in c]
    u = [half(0.5), 0, 0, 0, half(-3.0), half(2**-20), half(1000.0), 0]  # s at byte 0, v at byte 8
    stock = await run(F16, *SOFT_WEBGPU, arg={"a": a, "b": b, "c": c32, "u": u})
    assert stock == {"features": []}, stock  # without the switch: stock SwiftShader, no shader-f16
    got = await run(F16, *SOFT_WEBGPU, "--lds-swiftshader=ext", arg={"a": a, "b": b, "c": c32, "u": u})
    assert "shader-f16" in got["features"], got
    want_o, want_w = [], []
    for (x, y), hx, hy, cv in zip(pairs, a, b, c32, strict=True):
        x, y = value(hx), value(hy)
        f32 = struct.unpack("<f", struct.pack("<I", cv))[0]
        want_o += [half(x + y), half(x * y), half(x / y), half(math.sqrt(abs(x))), half(value(half(x + y)) - x),
                   half(f32)]  # fmt: skip
        want_w += [hx | hy << 16, struct.unpack("<I", struct.pack("<f", x))[0]]
    assert got["o"] == want_o, [(i, g, w) for i, (g, w) in enumerate(zip(got["o"], want_o, strict=True)) if g != w]
    assert got["w"] == want_w
    # the cases the rounding rules decide: ties to even, overflow, a subnormal result, per-step rounding
    assert got["o"][0] == 0x3C00 and got["o"][6] == 0x3C02 and got["o"][12] == 0x7C00 and got["o"][18] == 0x7BFF
    assert got["o"][24] == 0x03FF and got["o"][43] == 0 and got["o"][49] == 0x0002 and got["o"][4] == 0
    assert got["t"] == [u[0], u[5], u[6], u[4], b[0], a[0], b[0], 0]


@needs_primitive_index
async def test_primitive_index_reaches_a_fragment_shader_on_swiftshader():
    """Patch 0055: with --lds-swiftshader=ext SwiftShader's adapter has primitive-index (stock: not, as it has no
    geometry shaders) and @builtin(primitive_index) counts the primitives of a draw, from 0 in each instance."""
    assert await run(PRIMITIVE, *SOFT_WEBGPU) == {"has": False}
    got = await run(PRIMITIVE, *SOFT_WEBGPU, "--lds-swiftshader=ext")
    assert got == {"has": True, "both": [50, 100], "second": [0, 50], "instances": [0, 50]}, got


@pytest.mark.skipif("swiftshader_subgroups" not in _features(), reason="requires 0182")
@pytest.mark.parametrize("lo,hi", [(8, 8), (16, 16), (32, 32), (32, 64), (64, 128)])
async def test_compute_subgroups(lo, hi):
    from tests.support.webgpu_execution import SUBGROUPS, expected_subgroups

    got = await run(f"({SUBGROUPS})", *SOFT_WEBGPU, f"--lds-swiftshader=sg{lo}-{hi}")
    assert got == expected_subgroups(lo, hi)


@pytest.mark.skipif("swiftshader_buffers" not in _features(), reason="requires 0183")
@pytest.mark.parametrize("size,storage", [(4294967292, 4294967292), (4294967292, 2147483644), (2147483648, 2147483644)])
async def test_software_buffer_oom(size, storage):
    from tests.support.webgpu_execution import BUFFERS

    limits = {"maxBufferSize": size, "maxStorageBufferBindingSize": storage}
    got = await run(f"({BUFFERS})", *SOFT_WEBGPU, "--lds-swiftshader=limits", caps(limits=limits))
    assert got == [[size, storage, 65536]] * 2 + [True] * 6 + [123]


@pytest.mark.skipif("swiftshader_atomic_vec2u" not in _features(), reason="requires 0184")
async def test_racing_storage_pair_atomics():
    result = await run(
        """async () => {
            const a = await navigator.gpu.requestAdapter();
            const d = await a.requestDevice({requiredFeatures:['atomic-vec2u-min-max']});
            const module = d.createShaderModule({code:`
                enable atomic_vec2u_min_max;
                @group(0) @binding(0) var<storage,read_write> data:array<atomic<vec2u>>;
                @compute @workgroup_size(256)
                fn main(@builtin(global_invocation_id) g:vec3u) {
                    let v=g.x;
                    let pair=vec2u(0xffffffffu-v,v);
                    atomicStoreMax(&data[0],pair);
                    atomicStoreMin(&data[1],pair);
                    atomicStoreMax(&data[2+v%3],vec2u(v,0xaaaaaaaau));
                }`});
            const p=await d.createComputePipelineAsync({layout:'auto',compute:{module,entryPoint:'main'}});
            const b=d.createBuffer({size:40,usage:GPUBufferUsage.STORAGE|GPUBufferUsage.COPY_SRC|GPUBufferUsage.COPY_DST});
            d.queue.writeBuffer(b,8,new Uint32Array([0xffffffff,0xffffffff]));
            const read=d.createBuffer({size:40,usage:GPUBufferUsage.MAP_READ|GPUBufferUsage.COPY_DST});
            const enc=d.createCommandEncoder(),pass=enc.beginComputePass();
            pass.setPipeline(p);
            pass.setBindGroup(0,d.createBindGroup({layout:p.getBindGroupLayout(0),entries:[{binding:0,resource:{buffer:b}}]}));
            pass.dispatchWorkgroups(1024);
            pass.end();
            enc.copyBufferToBuffer(b,0,read,0,40);
            d.queue.submit([enc.finish()]);
            await read.mapAsync(GPUMapMode.READ);
            return Array.from(new Uint32Array(read.getMappedRange()));
        }""",
        *SOFT_WEBGPU, "--lds-swiftshader=ext",
    )
    hi = 0xAAAAAAAA
    assert result == [0xFFFC0000, 262143, 0xFFFFFFFF, 0, 262143, hi, 262141, hi, 262142, hi]


@pytest.mark.skipif("swiftshader_subgroups" not in _features(), reason="requires 0182")
async def test_fragment_subgroups():
    from tests.support.webgpu_execution import FRAGMENT, expected_fragments

    got = await run(f"({FRAGMENT})", *SOFT_WEBGPU, "--lds-swiftshader=sg32-64")
    assert got == expected_fragments(64)
