"""WebGPU on the real engine (LDS WebKit patches 0067-0069, WebCore's WebGPU on Dawn's Vulkan CPU
adapter). Proof tests of the prefix: each skips, saying which patch it needs, unless the prefix the backend loads lists
the build feature webgpu and 0068's webgpu_caps (lds-webkit.json), and then shows in the page, through webkit.run as
the Device Lab passes it (a device with an adapter, env.webgpu_caps, env.webgl_identity):

- navigator.gpu and the GPU* globals; requestAdapter() and requestDevice(); a buffer copy read back with mapAsync;
- a render pass to a 'webgpu' canvas read through drawImage/getImageData and toDataURL; a WGSL render pipeline and a
  compute pipeline (Tint), error scopes, uncaptured errors and device loss;
- the adapter's identity is the device's, never this host's: GPUAdapterInfo is Safari's "apple" (or the device's
  name's first word), isFallbackAdapter false, no "llvmpipe"/"lavapipe"/"mesa" anywhere; the features are the
  device's allow-list in its order and the limits lowered, both enforced by requestDevice;
- without a device that had WebGPU the switch stays off: no navigator.gpu (the stock GTK surface);
- WebGPU runs in the sandboxed GPU process (0070), on the prefix's SwiftShader (lib/swiftshader: the GPU process
  maps it and no other Vulkan driver, the web process no Vulkan at all)
  with the LDS Chromium series' raised limits and features: an Apple GPU's 11 bind groups bound and used by a
  shader, primitive-index drawn.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.runtime import webkit

pytestmark = pytest.mark.usefixtures("webkit_engine")  # the patched WebKitGTK: a stock library fails, none skips
PAGE = b"<!doctype html><meta charset=utf-8><title>lds</title><body>"
HOST_NAMES = ("llvmpipe", "lavapipe", "mesa", "swiftshader", "vulkan", "intel", "nvidia", "amd", "radeon")


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def url():
    """A page on 127.0.0.1: a secure context (WebGPU is SecureContext only)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def needs_webgpu() -> None:
    have = webkit.features()
    if not {"webgpu", "webgpu_caps"} <= have:
        pytest.skip(f"the LDS WebKitGTK prefix ({webkit.prefix()}) lacks WebGPU on Dawn (build feature webgpu, "
                    "native/webkit 0067-0069, feature webgpu_caps): build it with native/webkit/build.sh")  # fmt: skip


def page(url: str, script: str, env: dict | None = None, webgpu: bool = True) -> dict:
    out = webkit.run(env or {}, url, action="call_async", script=script, timeout_ms=60000,
                     device={"webgpu": True} if webgpu else {})  # fmt: skip
    return json.loads(out["result"])


BASICS = """const out = {gpu: typeof navigator.gpu, globals: ['GPU', 'GPUAdapter', 'GPUDevice', 'GPUBuffer',
    'GPUCanvasContext', 'GPUTexture', 'GPUShaderStage'].filter((k) => k in window)};
  if (!navigator.gpu) return JSON.stringify(out);
  out.preferred = navigator.gpu.getPreferredCanvasFormat();
  const adapter = await navigator.gpu.requestAdapter();
  if (!adapter) return JSON.stringify(out);
  const i = adapter.info;
  out.info = {vendor: i.vendor, architecture: i.architecture, device: i.device, description: i.description,
    fallback: i.isFallbackAdapter};
  out.features = [...adapter.features];
  const L = adapter.limits;
  out.limits = {maxBindGroups: L.maxBindGroups, maxTextureDimension2D: L.maxTextureDimension2D,
    minUniformBufferOffsetAlignment: L.minUniformBufferOffsetAlignment};
  // refused requests on adapters of their own (a device a request gets consumes its adapter, as WebGPU says)
  const fail = async (p) => { try { await p; return 'resolved'; } catch (e) { return e.name; } };
  const limit = {maxBindGroups: out.limits.maxBindGroups + 1};
  out.tooManyGroups = await fail((await navigator.gpu.requestAdapter()).requestDevice({requiredLimits: limit}));
  const feature = ['timestamp-query'];
  out.foreignFeature = await fail((await navigator.gpu.requestAdapter()).requestDevice({requiredFeatures: feature}));
  const device = await adapter.requestDevice();
  out.deviceLimits = device.limits.maxBindGroups;
  const src = device.createBuffer({size: 4, usage: GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST});
  const read = device.createBuffer({size: 4, usage: GPUBufferUsage.COPY_DST | GPUBufferUsage.MAP_READ});
  device.queue.writeBuffer(src, 0, new Uint32Array([42]));
  let enc = device.createCommandEncoder();
  enc.copyBufferToBuffer(src, 0, read, 0, 4);
  device.queue.submit([enc.finish()]);
  await read.mapAsync(GPUMapMode.READ);
  out.readback = new Uint32Array(read.getMappedRange())[0];
  read.unmap();
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 4;
  const context = canvas.getContext('webgpu');
  context.configure({device, format: out.preferred, alphaMode: 'opaque'});
  enc = device.createCommandEncoder();
  enc.beginRenderPass({colorAttachments: [{view: context.getCurrentTexture().createView(), loadOp: 'clear',
    storeOp: 'store', clearValue: {r: 0, g: 1, b: 0, a: 1}}]}).end();
  device.queue.submit([enc.finish()]);
  const reader = document.createElement('canvas').getContext('2d');
  reader.drawImage(canvas, 0, 0);
  out.pixel = [...reader.getImageData(1, 1, 1, 1).data];
  return JSON.stringify(out);"""

RENDER = """const out = {};
  const adapter = await navigator.gpu.requestAdapter();
  const device = await adapter.requestDevice();
  const errors = [];
  device.addEventListener('uncapturederror', (e) => errors.push(e.error.constructor.name));
  const module = device.createShaderModule({code: `
    @vertex fn vs(@builtin(vertex_index) i: u32) -> @builtin(position) vec4f {
      let p = array(vec2f(-1, -1), vec2f(3, -1), vec2f(-1, 3));
      return vec4f(p[i], 0, 1);
    }
    @fragment fn fs() -> @location(0) vec4f { return vec4f(1, 0, 0, 1); }
    @group(0) @binding(0) var<storage, read_write> data: array<u32>;
    @compute @workgroup_size(4) fn cs(@builtin(global_invocation_id) id: vec3u) { data[id.x] = id.x * id.x + 7; }`});
  out.messages = (await module.getCompilationInfo()).messages.length;
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 8;
  const context = canvas.getContext('webgpu');
  const format = navigator.gpu.getPreferredCanvasFormat();
  context.configure({device, format, alphaMode: 'premultiplied'});
  const pipeline = await device.createRenderPipelineAsync({layout: 'auto', vertex: {module, entryPoint: 'vs'},
    fragment: {module, entryPoint: 'fs', targets: [{format}]}});
  let encoder = device.createCommandEncoder();
  const pass = encoder.beginRenderPass({colorAttachments: [{view: context.getCurrentTexture().createView(),
    loadOp: 'clear', storeOp: 'store', clearValue: {r: 0, g: 0, b: 1, a: 1}}]});
  pass.setPipeline(pipeline);
  pass.draw(3);
  pass.end();
  device.queue.submit([encoder.finish()]);
  const url = canvas.toDataURL();
  out.png = url.slice(0, 22);
  const image = new Image();
  await new Promise((ok) => { image.onload = ok; image.src = url; });
  const reader = document.createElement('canvas').getContext('2d');
  reader.drawImage(image, 0, 0);
  out.render = [...reader.getImageData(4, 4, 1, 1).data];
  const compute = device.createComputePipeline({layout: 'auto', compute: {module, entryPoint: 'cs'}});
  const storage = device.createBuffer({size: 16, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC});
  const read = device.createBuffer({size: 16, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST});
  const group = device.createBindGroup({layout: compute.getBindGroupLayout(0),
    entries: [{binding: 0, resource: {buffer: storage}}]});
  encoder = device.createCommandEncoder();
  const cpass = encoder.beginComputePass();
  cpass.setPipeline(compute);
  cpass.setBindGroup(0, group);
  cpass.dispatchWorkgroups(1);
  cpass.end();
  encoder.copyBufferToBuffer(storage, 0, read, 0, 16);
  device.queue.submit([encoder.finish()]);
  await read.mapAsync(GPUMapMode.READ);
  out.compute = [...new Uint32Array(read.getMappedRange())];
  read.unmap();
  device.pushErrorScope('validation');
  device.createBuffer({size: 4, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.STORAGE});
  const scoped = await device.popErrorScope();
  out.scoped = scoped ? scoped.constructor.name : null;
  device.createBuffer({size: 4, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.STORAGE});
  await device.queue.onSubmittedWorkDone();
  await new Promise((ok) => setTimeout(ok, 200));
  out.uncaptured = errors;
  const lost = device.lost;
  device.destroy();
  out.lost = (await lost).reason;
  return JSON.stringify(out);"""


WORKER = """const code = `onmessage = async () => {
  try {
    const a = await navigator.gpu.requestAdapter();
    const d = await a.requestDevice();
    const src = d.createBuffer({size: 4, usage: GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST});
    const read = d.createBuffer({size: 4, usage: GPUBufferUsage.COPY_DST | GPUBufferUsage.MAP_READ});
    d.queue.writeBuffer(src, 0, new Uint32Array([42]));
    const e = d.createCommandEncoder();
    e.copyBufferToBuffer(src, 0, read, 0, 4);
    d.queue.submit([e.finish()]);
    await read.mapAsync(GPUMapMode.READ);
    const canvas = new OffscreenCanvas(4, 4);
    const ctx = canvas.getContext('webgpu');
    ctx.configure({device: d, format: navigator.gpu.getPreferredCanvasFormat(), alphaMode: 'opaque'});
    const enc = d.createCommandEncoder();
    enc.beginRenderPass({colorAttachments: [{view: ctx.getCurrentTexture().createView(), loadOp: 'clear',
      storeOp: 'store', clearValue: {r: 0, g: 0, b: 1, a: 1}}]}).end();
    d.queue.submit([enc.finish()]);
    const bitmap = canvas.transferToImageBitmap();
    const c2 = new OffscreenCanvas(4, 4).getContext('2d');
    c2.drawImage(bitmap, 0, 0);
    const readback = new Uint32Array(read.getMappedRange())[0];
    postMessage({info: a.info.vendor, readback, pixel: [...c2.getImageData(1, 1, 1, 1).data]});
  } catch (e) { postMessage({error: String(e)}); }
};`;
const w = new Worker(URL.createObjectURL(new Blob([code])));
const out = await new Promise((ok) => {
  w.onmessage = (e) => ok(e.data); w.postMessage(0); setTimeout(() => ok('timeout'), 20000);
});
return JSON.stringify(out);"""


def test_webgpu_in_a_dedicated_worker_with_an_offscreen_canvas(url):
    """0069: a worker's WebGPU is created in the web process too (its callbacks on the worker's thread): adapter info,
    a buffer readback and an OffscreenCanvas 'webgpu' context read through transferToImageBitmap."""
    needs_webgpu()
    out = page(url, WORKER)
    assert out == {"info": "apple", "readback": 42, "pixel": [0, 0, 255, 255]}, out


def no_host_name(value) -> None:
    text = json.dumps(value).lower()
    assert not [n for n in HOST_NAMES if n in text], value


def test_webgpu_adapter_device_buffer_and_canvas_readback(url):
    """0067-0069 with a device's adapter: navigator.gpu with its globals, Safari's preferred format, an adapter and a
    device, a buffer copy read back and a cleared canvas read through drawImage; GPUAdapterInfo is Safari's own
    ("apple" in each field, no fallback adapter), never the software adapter's or this host's."""
    needs_webgpu()
    out = page(url, BASICS)
    names = {"GPU", "GPUAdapter", "GPUDevice", "GPUBuffer", "GPUCanvasContext", "GPUTexture", "GPUShaderStage"}
    assert out["gpu"] == "object" and set(out["globals"]) == names, out
    assert out["preferred"] == "bgra8unorm", out
    assert out["info"] == {"vendor": "apple", "architecture": "apple", "device": "apple", "description": "apple",
                           "fallback": False}, out  # fmt: skip
    no_host_name(out)
    assert out["readback"] == 42, out
    assert out["pixel"] == [0, 255, 0, 255], out


def test_the_device_identity_features_and_limits_are_reported_and_enforced(url):
    """0068: LDS_WEBGPU_ADAPTER (the device's name: its first word in each field), LDS_WEBGPU_FEATURES (the device's
    allow-list, in its order; a feature outside it is a TypeError) and LDS_WEBGPU_LIMITS (lowered; requestDevice
    refuses more with an OperationError), as the Device Lab passes them (env.webgl_identity, env.webgpu_caps)."""
    needs_webgpu()
    own = page(url, BASICS)
    names = ("texture-compression-bc", "float32-filterable", "depth32float-stencil8", "shader-f16")
    wanted = [f for f in names if f in own["features"]][::-1]  # the device's order, not the adapter's
    env = {"webgl_identity": {"mode": "device", "webgpu": {"vendor": "Apple M2"}},
           "webgpu_caps": {"features": wanted, "limits": {"maxBindGroups": 4, "maxTextureDimension2D": 8192,
                                                          "minUniformBufferOffsetAlignment": 256}}}  # fmt: skip
    out = page(url, BASICS, env=env)
    assert out["info"]["vendor"] == out["info"]["description"] == "apple" and out["info"]["fallback"] is False, out
    assert out["features"] == wanted, (out["features"], own["features"])
    assert out["limits"] == {"maxBindGroups": 4, "maxTextureDimension2D": 8192, "minUniformBufferOffsetAlignment": 256}
    assert out["tooManyGroups"] == "OperationError" and out["deviceLimits"] == 4, out
    assert out["foreignFeature"] == "TypeError", out  # timestamp-query is not in the device's list
    assert (out["readback"], out["pixel"]) == (42, [0, 255, 0, 255]), out
    no_host_name(out)


def test_render_and_compute_pipelines_errors_and_loss(url):
    """A WGSL render pipeline draws on the canvas (toDataURL a PNG with the red triangle over the blue clear), a compute
    pipeline writes a storage buffer read back by mapAsync, a validation error is caught by an error scope and another
    reaches uncapturederror, and destroy() resolves device.lost with "destroyed"."""
    needs_webgpu()
    out = page(url, RENDER)
    assert out["messages"] == 0 and out["png"] == "data:image/png;base64,", out
    assert out["render"] == [255, 0, 0, 255], out
    assert out["compute"] == [7, 8, 11, 16], out
    assert out["scoped"] == "GPUValidationError" and out["uncaptured"] == ["GPUValidationError"], out
    assert out["lost"] == "destroyed", out


def test_without_a_device_that_had_webgpu_there_is_no_navigator_gpu(url):
    """The stock WebGPU feature switch stays off unless the device had an adapter: no navigator.gpu, GPU, GPUAdapter,
    GPUDevice, GPUCanvasContext or GPUTexture, the stock GTK surface. GPUBuffer and GPUShaderStage stay, as on the
    stock library: WebKit's bindings generator drops EnabledBySetting where an IDL file starts with typedefs (the
    WebGPU IDLs' "bugs.webkit.org/232548" lines), so Safari's own bindings have them whatever WebGPUEnabled is."""
    needs_webgpu()
    out = page(url, BASICS, webgpu=False)
    assert out == {"gpu": "undefined", "globals": ["GPUBuffer", "GPUShaderStage"]}, out


BIND_GROUPS = """const out = {};
  const adapter = await navigator.gpu.requestAdapter();
  out.adapterMaxBindGroups = adapter.limits.maxBindGroups;
  const device = await adapter.requestDevice({requiredLimits: {maxBindGroups: 11}});
  out.deviceMaxBindGroups = device.limits.maxBindGroups;
  const errors = [];
  device.addEventListener('uncapturederror', (e) => errors.push(e.error.message.slice(0, 200)));
  const module = device.createShaderModule({code: `
    @group(10) @binding(0) var<storage, read_write> data: array<u32>;
    @group(0) @binding(0) var<storage, read> input: array<u32>;
    @compute @workgroup_size(4) fn cs(@builtin(global_invocation_id) id: vec3u) {
      data[id.x] = input[id.x] * 3 + 1;
    }`});
  const layouts = [];
  for (let g = 0; g < 11; ++g) {
    const type = g === 0 ? 'read-only-storage' : 'storage';
    layouts.push(device.createBindGroupLayout({entries: g === 0 || g === 10
      ? [{binding: 0, visibility: GPUShaderStage.COMPUTE, buffer: {type}}] : []}));
  }
  const layout = device.createPipelineLayout({bindGroupLayouts: layouts});
  const pipeline = device.createComputePipeline({layout, compute: {module, entryPoint: 'cs'}});
  const input = device.createBuffer({size: 16, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST});
  device.queue.writeBuffer(input, 0, new Uint32Array([1, 2, 3, 4]));
  const storage = device.createBuffer({size: 16, usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC});
  const read = device.createBuffer({size: 16, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST});
  const encoder = device.createCommandEncoder();
  const pass = encoder.beginComputePass();
  pass.setPipeline(pipeline);
  for (let g = 0; g < 11; ++g) {
    const buffer = g === 0 ? input : storage;
    const entries = g === 0 || g === 10 ? [{binding: 0, resource: {buffer}}] : [];
    pass.setBindGroup(g, device.createBindGroup({layout: layouts[g], entries}));
  }
  pass.dispatchWorkgroups(1);
  pass.end();
  encoder.copyBufferToBuffer(storage, 0, read, 0, 16);
  device.queue.submit([encoder.finish()]);
  await read.mapAsync(GPUMapMode.READ);
  out.result = [...new Uint32Array(read.getMappedRange())];
  await device.queue.onSubmittedWorkDone();
  out.errors = errors;
  return JSON.stringify(out);"""

PRIMITIVE_INDEX = """const adapter = await navigator.gpu.requestAdapter();
  const device = await adapter.requestDevice({requiredFeatures: ['primitive-index']});
  const module = device.createShaderModule({code: `enable primitive_index;
    @vertex fn vs(@builtin(vertex_index) i: u32) -> @builtin(position) vec4f {
      let p = array(vec2f(-1, -1), vec2f(1, -1), vec2f(-1, 1), vec2f(1, -1), vec2f(1, 1), vec2f(-1, 1));
      return vec4f(p[i], 0, 1);
    }
    @fragment fn fs(@builtin(primitive_index) id: u32) -> @location(0) vec4f {
      return select(vec4f(0, 1, 0, 1), vec4f(1, 0, 0, 1), id == 0u);
    }`});
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 8;
  const context = canvas.getContext('webgpu');
  const format = navigator.gpu.getPreferredCanvasFormat();
  context.configure({device, format, alphaMode: 'opaque'});
  const pipeline = device.createRenderPipeline({layout: 'auto', vertex: {module, entryPoint: 'vs'},
    fragment: {module, entryPoint: 'fs', targets: [{format}]}});
  const encoder = device.createCommandEncoder();
  const pass = encoder.beginRenderPass({colorAttachments: [{view: context.getCurrentTexture().createView(),
    loadOp: 'clear', storeOp: 'store', clearValue: {r: 0, g: 0, b: 1, a: 1}}]});
  pass.setPipeline(pipeline);
  pass.draw(6);
  pass.end();
  device.queue.submit([encoder.finish()]);
  const reader = document.createElement('canvas').getContext('2d');
  reader.drawImage(canvas, 0, 0);
  const at = (x, y) => [...reader.getImageData(x, y, 1, 1).data];
  return JSON.stringify({first: at(1, 6), second: at(6, 1)});"""


def needs_swiftshader() -> None:
    needs_webgpu()
    if "webgpu_swiftshader" not in webkit.features():
        pytest.skip(f"the LDS WebKitGTK prefix ({webkit.prefix()}) has no SwiftShader of its own (lib/swiftshader, "
                    "build.sh): its WebGPU runs on this host's lavapipe")  # fmt: skip


def test_webgpu_runs_in_the_sandboxed_gpu_process_on_the_prefixs_swiftshader_alone(url):
    """0070: WebGPU runs in WebKit's GPU process, as Safari's, never in the web process that holds the page. The GPU
    process of a WebGPU page maps lib/swiftshader's libvk_swiftshader.so (Windows: vk_swiftshader.dll, through the
    prefix's own bin/vulkan-1.dll) and no other Vulkan driver (no lavapipe, no GPU driver of this host); the web
    process maps no Vulkan loader and no driver at all. On Linux the GPU process is in bubblewrap's sandbox: the
    seccomp filter, no_new_privs, its own mount, PID and network namespaces. On macOS (mac 0021) the Cocoa GPU process,
    in its own sandbox, maps Frameworks/swiftshader's libvk_swiftshader.dylib through Frameworks/libvulkan.dylib."""
    needs_swiftshader()
    if "webgpu_gpu_process" not in webkit.features():
        pytest.skip(f"the LDS WebKit prefix ({webkit.prefix()}) runs WebGPU in the web process: build 0070")
    import os
    import sys
    import time
    import uuid

    import psutil

    from tests.support.procmaps import mapped_paths

    windows, mac = sys.platform == "win32", sys.platform == "darwin"
    mark = uuid.uuid4().hex
    os.environ["LDS_TEST_RUN"] = mark  # inherited by this run's processes only (macOS: as __XPC_LDS_TEST_RUN)
    seen: dict[str, dict] = {}
    names = {f"WebKit{kind}Process{'.exe' if windows else ''}": kind for kind in ("Web", "GPU")}
    if mac:
        names = {f"com.apple.WebKit.{name}{dev}": kind for name, kind in (("WebContent", "Web"), ("GPU", "GPU"))
                 for dev in ("", ".Development")}  # a build's services are the Development ones

    def look() -> None:
        time.sleep(4)  # the adapter loaded, the page waiting
        for proc in psutil.process_iter(["name"]):
            try:
                if proc.info["name"] in names and proc.environ().get("LDS_TEST_RUN") == mark:
                    info = {"maps": mapped_paths(proc)}
                    if not windows and not mac:
                        status = open(f"/proc/{proc.pid}/status").read()
                        info["seccomp"] = "\nSeccomp:\t2\n" in status
                        info["no_new_privs"] = "\nNoNewPrivs:\t1\n" in status
                        info["namespaces"] = sorted(n for n in ("mnt", "pid", "net") if os.readlink(
                            f"/proc/{proc.pid}/ns/{n}") != os.readlink(f"/proc/self/ns/{n}"))  # fmt: skip
                    seen.setdefault(names[proc.info["name"]], {})[str(proc.pid)] = info
            except (psutil.Error, OSError):
                pass

    watch = threading.Thread(target=look)
    watch.start()
    try:
        page(url, "await navigator.gpu.requestAdapter(); await new Promise((r) => setTimeout(r, 7000));"
                  " return JSON.stringify({});")  # fmt: skip
    finally:
        watch.join()
        os.environ.pop("LDS_TEST_RUN", None)
    assert seen.get("Web") and seen.get("GPU"), seen.keys()

    def drivers(kind: str) -> list[str]:
        maps = [m.lower() if windows else m for p in seen[kind].values() for m in p["maps"]]
        return sorted({m for m in maps if "vulkan" in m.lower() or "lvp" in m.lower() or "swiftshader" in m.lower()
                       or "_icd" in m.lower() or "/dri/" in m or "driverstore" in m.lower()
                       or "moltenvk" in m.lower()})  # fmt: skip

    gpu = drivers("GPU")
    if windows:  # the loader beside WebKit2.dll, never System32's; no GPU driver (DriverStore: Intel, NVIDIA, AMD)
        ours = str(webkit.prefix() / "lib" / "swiftshader" / "vk_swiftshader.dll").lower()
        assert str(webkit.prefix() / "bin" / "vulkan-1.dll").lower() in gpu, gpu
        host = ("system32", "driverstore")
    elif mac:  # the loader beside libANGLE-shared, never another (MoltenVK, a Vulkan SDK's)
        ours = str(webkit.prefix() / "Frameworks" / "swiftshader" / "libvk_swiftshader.dylib")
        assert str(webkit.prefix() / "Frameworks" / "libvulkan.dylib") in gpu, gpu
        host = ("moltenvk", "/usr/local/", "/opt/homebrew/")
    else:
        ours = str(webkit.prefix() / "lib" / "swiftshader" / "libvk_swiftshader.so")
        host = ("libvulkan_", "lvp", "/dri/")
    assert ours in gpu, gpu
    assert [d for d in gpu if any(h in d for h in host)] == [], gpu
    assert drivers("Web") == [], drivers("Web")  # Dawn, Tint and SwiftShader never run beside the page
    if not windows and not mac:
        for info in seen["GPU"].values():
            assert info["seccomp"] and info["no_new_privs"] and info["namespaces"] == ["mnt", "net", "pid"], info


EXTERNAL = """const out = {};
  const d = await (await navigator.gpu.requestAdapter()).requestDevice();
  const c = document.createElement('canvas'); c.width = 2; c.height = 2; const x = c.getContext('2d');
  x.fillStyle = 'rgb(255, 0, 0)'; x.fillRect(0, 0, 2, 1); x.fillStyle = 'rgba(0, 0, 255, 0.5)'; x.fillRect(0, 1, 2, 1);
  const read = async (format, opts, dest) => {
    const t = d.createTexture({size: [2, 2], format, usage: GPUTextureUsage.COPY_DST | GPUTextureUsage.COPY_SRC |
      GPUTextureUsage.RENDER_ATTACHMENT | GPUTextureUsage.TEXTURE_BINDING});
    d.queue.copyExternalImageToTexture({source: c, ...opts}, {texture: t, ...dest}, [2, 2]);
    const b = d.createBuffer({size: 512, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST});
    const e = d.createCommandEncoder(); e.copyTextureToBuffer({texture: t}, {buffer: b, bytesPerRow: 256}, [2, 2]);
    d.queue.submit([e.finish()]); await b.mapAsync(GPUMapMode.READ);
    const px = new Uint8Array(b.getMappedRange()); return [Array.from(px.slice(0, 4)), Array.from(px.slice(256, 260))];
  };
  out.rgba = await read('rgba8unorm', {}, {});
  out.bgra = await read('bgra8unorm', {}, {});
  out.flipped = await read('rgba8unorm', {flipY: true}, {});
  out.premultiplied = await read('rgba8unorm', {}, {premultipliedAlpha: true});
  const video = document.createElement('video');
  try { d.importExternalTexture({source: video}); out.imported = 'returned'; } catch (e) { out.imported = e.name; }
  // the page's WebGPU goes on after the refused import (it hung: webgpu-4)
  const buf = d.createBuffer({size: 4, usage: GPUBufferUsage.UNIFORM});
  const layout = d.createBindGroupLayout({entries: [{binding: 0, visibility: GPUShaderStage.FRAGMENT, buffer: {}}]});
  d.pushErrorScope('validation'); d.createBindGroup({layout, entries: [{binding: 0, resource: {buffer: buf}}]});
  out.after = String(await d.popErrorScope()); out.adapterAgain = !!(await navigator.gpu.requestAdapter());
  return JSON.stringify(out);"""


def test_external_images_are_converted_and_an_import_is_refused_without_ending_webgpu(url):
    """webgpu-4 (0069, 0070): copyExternalImageToTexture of a canvas puts its pixels in the destination's format
    (bgra8unorm swapped, no longer R and B exchanged), flips rows with flipY and premultiplies with premultipliedAlpha
    (the stock non-Cocoa build ignored all three); importExternalTexture throws InvalidStateError on Dawn, and the
    page's WebGPU goes on: createBindGroup is answered, requestAdapter gives an adapter (the GPU connection ended)."""
    needs_webgpu()
    out = page(url, EXTERNAL)
    red, alpha = [255, 0, 0, 255], out["rgba"][1][3]  # the canvas keeps 0.5 as 127 or 128
    assert alpha in (127, 128) and out["rgba"] == [red, [0, 0, 255, alpha]], out
    assert out["bgra"] == [[0, 0, 255, 255], [255, 0, 0, alpha]], out
    assert out["flipped"] == [[0, 0, 255, alpha], red], out
    assert out["premultiplied"][0] == red and out["premultiplied"][1][2] in (127, 128), out
    assert out["imported"] == "InvalidStateError" and out["after"] == "null" and out["adapterAgain"], out


VIDEO = """const out = {};
  const d = await (await navigator.gpu.requestAdapter()).requestDevice();
  const src = document.createElement('canvas'); src.width = src.height = 16; const sx = src.getContext('2d');
  const paint = () => { sx.fillStyle = 'rgb(250, 20, 20)'; sx.fillRect(0, 0, 16, 8); sx.fillStyle = 'rgb(20, 20, 250)';
    sx.fillRect(0, 8, 16, 8); };
  paint();
  const at = (px, stride, w, h) => [2, h - 3].map((y) => Array.from(px.slice(y * stride + 8, y * stride + 12)));
  const copy = async (source, w, h) => {  // copyExternalImageToTexture, read back: pixel (2, 2) and (2, h - 3)
    const t = d.createTexture({size: [w, h], format: 'rgba8unorm', usage: GPUTextureUsage.COPY_DST |
      GPUTextureUsage.COPY_SRC | GPUTextureUsage.RENDER_ATTACHMENT});
    d.queue.copyExternalImageToTexture({source}, {texture: t}, [w, h]);
    const b = d.createBuffer({size: 256 * h, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST});
    const e = d.createCommandEncoder(); e.copyTextureToBuffer({texture: t}, {buffer: b, bytesPerRow: 256}, [w, h]);
    d.queue.submit([e.finish()]); await b.mapAsync(GPUMapMode.READ);
    return at(new Uint8Array(b.getMappedRange()), 256, w, h);
  };
  const drawn = (source, w, h) => {  // what a 2D canvas draws of it, the same pixels
    const c = document.createElement('canvas'); c.width = w; c.height = h; const x = c.getContext('2d');
    x.drawImage(source, 0, 0, w, h); return at(x.getImageData(0, 0, w, h).data, 4 * w, w, h);
  };
  const frame = new VideoFrame(src, {timestamp: 0});
  out.frame = await copy(frame, 16, 16); out.frameDrawn = drawn(frame, 16, 16); frame.close();
  const v = document.createElement('video'); v.muted = true; v.srcObject = src.captureStream(30);
  document.body.appendChild(v); v.play().catch(() => {});
  for (const t0 = performance.now(); v.readyState < 2 && performance.now() - t0 < 10000;) {
    paint(); await new Promise((r) => setTimeout(r, 50));
  }
  out.ready = v.readyState; const w = v.videoWidth, h = v.videoHeight;
  if (w && h) { out.video = await copy(v, w, h); out.videoDrawn = drawn(v, w, h); }
  return JSON.stringify(out);"""


def test_a_playing_video_and_a_video_frame_are_copied_as_a_canvas_draws_them(url):
    """webgpu-4 (0069, webgpu_external_video): copyExternalImageToTexture of a playing <video> (a canvas's stream) and
    of a WebCodecs VideoFrame gives the frame a 2D canvas draws of them (the GStreamer player has no
    nativeImageForCurrentTime: a video gave zeros before); a build without it still gives zeros, said here."""
    needs_webgpu()
    out = page(url, VIDEO)

    def near(a, b):  # the stream's colour conversion may round a channel
        return all(abs(x - y) <= 3 for p, q in zip(a, b, strict=True) for x, y in zip(p, q, strict=True))

    assert out["ready"] >= 2 and out["frameDrawn"][0][0] > 200 and out["videoDrawn"][1][2] > 200, out
    if "webgpu_external_video" not in webkit.features():
        assert out["video"] == [[0, 0, 0, 0]] * 2 and out["frame"] == [[0, 0, 0, 0]] * 2, out  # the gap, before it
        return
    assert near(out["frame"], out["frameDrawn"]) and near(out["video"], out["videoDrawn"]), out


def test_eleven_bind_groups_as_an_apple_gpu_s_bound_and_used(url):
    """The prefix's SwiftShader binds 16 descriptor sets (native/webkit/swiftshader 0001) and its Dawn holds 16 bind
    groups (native/webkit/dawn 0001), lowered to the device's 11 (LDS_WEBGPU_LIMITS): a compute shader reads group 0
    and writes group 10, eleven bind groups set, no validation error."""
    needs_swiftshader()
    out = page(url, BIND_GROUPS, env={"webgpu_caps": {"limits": {"maxBindGroups": 11}}})
    assert (out["adapterMaxBindGroups"], out["deviceMaxBindGroups"]) == (11, 11), out
    assert out["result"] == [4, 7, 10, 13] and out["errors"] == [], out


def test_primitive_index_is_drawn(url):
    """primitive-index on SwiftShader (LDS Chromium 0055 in the prefix's Dawn, its SwiftShader's PrimitiveId): two
    triangles of one quad drawn red (primitive 0) and green (primitive 1)."""
    needs_swiftshader()
    out = page(url, PRIMITIVE_INDEX)
    assert out == {"first": [255, 0, 0, 255], "second": [0, 255, 0, 255]}, out


def test_device_lab_verify_applies_the_webgpu_rows():
    """The Device Lab verify of a Safari device with WebGPU on this prefix: navigator.gpu, the adapter, the buffer
    readback and the canvas are APPLIED; a feature or limit the software adapter lacks is UNSUPPORTED with that reason,
    never a MISMATCH; the adapter info the page reads is Safari's."""
    needs_webgpu()
    from lds.devicelab import engines
    from lds.devicelab.resolve import HostInfo, resolve
    from lds.devicelab.schemas import LabProfileCreate
    from tests.unit.test_devicelab_engines import docs_of, safari_webgpu

    docs = docs_of(safari_webgpu())
    host = HostInfo("linux", None, True, {"Arial"}, webkit=True, webkit_features=webkit.features())
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": docs["gpu"]}, host)
    rep = engines.webkit_verify(r.env.model_dump(mode="json", exclude_none=True) if r.env else {}, docs, r.rows)
    rows = {x["parameter"]: x for x in rep["rows"] if "webgpu" in x["parameter"]}
    assert rows and not [x for x in rows.values() if x["result"] == "MISMATCH"], rows
    for p in ("capabilities.apis.gpu_webgpu", "gpu.webgpu", "gpu.webgpu.features", "gpu.webgpu.adapter",
              "gpu.webgpu.canvas_format", "gpu.webgpu.limits.maxTextureDimension2D"):  # fmt: skip
        assert rows[p]["result"] == "APPLIED", rows[p]
    for p in ("gpu.webgpu.readback", "gpu.webgpu.canvas"):  # the probe's own checks: INFO rows, as on Chromium
        assert (rows[p]["result"], rows[p]["observed"]) == ("INFO", "ready"), rows[p]
    assert rows["gpu.webgpu.adapter"]["observed"]["vendor"] == "apple"
    if "webgpu_swiftshader" in webkit.features():  # the prefix's SwiftShader: an Apple GPU's 11 bind groups, applied
        assert rows["gpu.webgpu.limits.maxBindGroups"]["result"] == "APPLIED", rows["gpu.webgpu.limits.maxBindGroups"]
    no_host_name(rows["gpu.webgpu.adapter"])
    lacking = [x for x in rows.values() if x["result"] == "UNSUPPORTED"]  # what lavapipe lacks, said so
    said = ("SwiftShader", "allows at most", "at least", "follows")  # the adapter's cause, or the per-stage rule
    assert all(any(s in x["reason"] for s in said) for x in lacking), lacking
