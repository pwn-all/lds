"""WebKit shader diagnostics and device errors in the page and its worker."""

import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_safari_apis import Page, needs, url  # noqa: F401
from tests.integration.test_webkit_safari_gpu import BOTH

pytestmark = pytest.mark.usefixtures("webkit_engine")
DEVICE = {"webgpu": True, "safari_platform": "mac", "safari272": "mac", "safari27": "mac"}

# WGSLCore reports zero-based columns in the scope text. ShaderModuleImpl
# adds one to the column in getCompilationInfo and preserves offset and length.
SHADERS = [
    ("fn f() { x = 1; }", "unresolved identifier 'x'", 9, 2),
    (
        "fn f() -> f32 { return 1u; }",
        "return statement type does not match its function return type, returned 'u32', expected 'f32'",
        16,
        9,
    ),
    ("fn f() { let a = 1; a = 2; }", "cannot assign to a value of type 'i32'", 22, 3),
    ("fn f( {", "Expected a Identifier, but got a {", 6, 0),
    ("@compute fn f() {}", "", 0, 0),
    ("@vertex fn f() -> f32 { return 1.0; }", "missing entry point IO attribute on return type", 18, 4),
    (
        "var<storage> a: array<bool>;",
        "type 'array<bool>' cannot be used in address space <storage> because it's not host-shareable",
        0,
        27,
    ),
    ("fn f() { let a = array<i32, 2>(1, 2)[5]; }", "index 5 is out of bounds [0..1]", 17, 22),
    ("enable nothing;", "Expected 'clip_distances', 'f16', 'primitive_index', or 'subgroups'", 0, 14),
    ("fn f() { f(); }", "encountered a dependency cycle: f -> f", 0, 15),
    (
        "@compute @workgroup_size(1) fn f(){discard;}",
        "discard statement cannot be used by compute pipeline stage",
        35,
        8,
    ),
    ("@compute @workgroup_size(1) fn f() {}", "", 0, 0),
]


def both(page, script):
    needs("safari_messages", "0221")
    result = webkit.run({}, page, action="call_async", device=DEVICE, timeout_ms=60000, script=script + BOTH)
    return json.loads(result["result"])


def test_shader_messages(url):  # noqa: F811
    script = """
async function run() {
    const d = await (await navigator.gpu.requestAdapter()).requestDevice();
    const results = [], stray = [];
    d.onuncapturederror = e => { e.preventDefault(); stray.push(e.error.message); };
    for (const code of SHADERS) {
        d.pushErrorScope('validation');
        const m = d.createShaderModule({code});
        m.label = 'shader';
        const e = await d.popErrorScope();
        const read = async () => (await m.getCompilationInfo()).messages.map(
            x => [x.type, x.message, x.lineNum, x.linePos, x.offset, x.length]);
        results.push([e && [e.constructor.name, e.message], await read(), await read()]);
    }
    d.destroy();
    return [results, stray];
}
"""
    expected = []
    for _, message, offset, length in SHADERS:
        errors = [["error", message, 1, offset + 1, offset, length]] if message else []
        text = f"1 error generated while compiling the shader:\n1:{offset}: {message}"
        expected.append([["GPUValidationError", text] if message else None, errors, errors])
    assert both(url, script.replace("SHADERS", json.dumps([s[0] for s in SHADERS]))) == [[expected, []]] * 2


def test_shader_warning_and_disabled_feature(url):  # noqa: F811
    script = """
async function run() {
    const d = await (await navigator.gpu.requestAdapter()).requestDevice();
    const results = [];
    const warning = 'diagnostic(warning,derivative_uniformity); @fragment fn f(@location(0) x:f32)' +
        ' -> @location(0) f32 { if x==0. {return dpdx(x);}return x;}';
    for (const code of [warning, 'enable f16;']) {
        d.pushErrorScope('validation');
        const m = d.createShaderModule({code});
        const e = await d.popErrorScope();
        const messages = (await m.getCompilationInfo()).messages.map(
            x => [x.type, x.message, x.lineNum, x.linePos, x.offset, x.length]);
        results.push([e && e.message, messages]);
    }
    d.destroy();
    return results;
}
"""
    disabled = "Extension 'f16' requires feature 'shader-f16' which is not enabled on this device"
    expected = [
        [None, [["warning", "call to 'dpdx' requires uniform control flow", 1, 118, 117, 7]]],
        [f"1 error generated while compiling the shader:\n0:0: {disabled}", [["error", disabled, 0, 1, 0, 0]]],
    ]
    assert both(url, script) == [expected, expected]


class MissingVideo(Page):
    def do_GET(self):
        if self.path == "/missing.mp4":
            self.send_error(404)
        else:
            super().do_GET()


def test_media_errors():
    needs("safari_messages", "0221")
    script = """
    const junk = new Uint8Array(64).fill(7);
    async function fail(doc, src) {
        const video = doc.createElement('video');
        const blob = URL.createObjectURL(new Blob([junk], {type:'video/mp4'}));
        try {
            const failed = new Promise(resolve => video.onerror = resolve);
            video.src = src || blob;
            await failed;
            return [video.error.code, video.error.message];
        } finally {
            video.removeAttribute('src');
            video.load();
            URL.revokeObjectURL(blob);
        }
    }
    const frame = document.body.appendChild(document.createElement('iframe'));
    const audio = new OfflineAudioContext(1, 1, 44100);
    return JSON.stringify([await fail(document), await fail(frame.contentDocument),
        await fail(document, '/missing.mp4'),
        await audio.decodeAudioData(junk.buffer).then(() => 'ok', e => [e.name, e.message])]);
    """
    with ThreadingHTTPServer(("127.0.0.1", 0), MissingVideo) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_address[1]}/"
            result = webkit.run({}, origin, action="call_async", device=DEVICE, timeout_ms=60000, script=script)
        finally:
            server.shutdown()
            thread.join()
    assert json.loads(result["result"]) == [[4, ""], [4, ""], [4, ""], ["EncodingError", "Decoding failed"]]


def test_device_errors(url):  # noqa: F811
    script = """
async function run() {
    const d = await (await navigator.gpu.requestAdapter()).requestDevice();
    const out = {}, U = GPUBufferUsage;
    const words = e => [e.name, e.message];
    const scoped = async (key, f) => {
        d.pushErrorScope('validation');
        f();
        const e = await d.popErrorScope();
        out[key] = e && [e.constructor.name, e.message];
    };
    const caught = async f => {
        try { await f(); return 'ok'; } catch (e) { return words(e); }
    };
    const module = d.createShaderModule({code: `
        @group(0) @binding(0) var<storage, read_write> a: array<f32>;
        @compute @workgroup_size(1) fn m() { a[0] = 1; }`});
    const missing = {layout:'auto', compute:{module, entryPoint:'none'}};
    const usage = () => d.createBuffer({size:4, usage:0});
    const size = () => d.createBuffer({label:'size',size:d.limits.maxBufferSize + 4, usage:U.STORAGE});
    await scoped('size', size);
    await scoped('usage', usage);
    await scoped('mapUsage', () => d.createBuffer({size:4, usage:U.MAP_READ | U.STORAGE}));
    const store = d.createBuffer({size:4, usage:U.STORAGE});
    await scoped('write', () => d.queue.writeBuffer(store, 0, new Uint8Array(4)));
    await scoped('texture', () => d.createTexture({size:[0,1], format:'rgba8unorm', usage:4}));
    out.format = await caught(() => d.createTexture({size:[3,3], format:'bc1-rgba-unorm', usage:4}));
    await scoped('sampler', () => d.createSampler({maxAnisotropy:0}));
    const entry = {binding:0, visibility:4, buffer:{}};
    const group = d.createBindGroupLayout({entries:[entry]});
    await scoped('bind', () => d.createBindGroup({layout:group, entries:[]}));
    await scoped('duplicate', () => d.createBindGroupLayout({entries:[entry, entry]}));
    await scoped('pipeline', () => d.createComputePipeline(missing));
    const layout = d.createPipelineLayout({bindGroupLayouts:[group]});
    await scoped('mismatch', () => d.createComputePipeline({layout, compute:{module}}));
    const spec = d.createShaderModule({code:'override x:u32; @compute @workgroup_size(x) fn f(){}'});
    await scoped('override', () => d.createComputePipeline({layout:'auto', compute:{module:spec}}));
    await scoped('provided', () => d.createComputePipeline({layout:'auto', compute:{module:spec, constants:{x:1}}}));
    const pipeline = d.createComputePipeline({layout:'auto', compute:{module}});
    for (const key of ['encoder','dispatch','unbound']) {
        const enc = d.createCommandEncoder();
        let pass;
        await scoped(key+'Before', () => {
            pass = enc.beginComputePass();
            if (key === 'encoder') return;
            if (key === 'unbound') pass.setPipeline(pipeline);
            pass.dispatchWorkgroups(1);
            pass.end();
        });
        await scoped(key, () => enc.finish());
    }
    const dest = d.createBuffer({size:4, usage:U.COPY_DST});
    const enc = d.createCommandEncoder();
    await scoped('clear', () => enc.clearBuffer(dest,8));
    await scoped('finish', () => enc.finish());
    const stack = d.createCommandEncoder();
    stack.pushDebugGroup('one');
    stack.pushDebugGroup('two');
    await scoped('stack', () => stack.finish());
    const cmd = d.createCommandEncoder().finish();
    await scoped('submit', () => d.queue.submit([cmd,cmd]));
    const b = d.createBuffer({size:4, usage:U.MAP_READ});
    d.pushErrorScope('validation');
    out.map = await caught(() => b.mapAsync(GPUMapMode.WRITE));
    out.mapScope = (await d.popErrorScope())?.message;
    out.async = await d.createComputePipelineAsync(missing).then(() => 'ok', e => [...words(e), e.reason]);
    out.limit = await caught(async () => (await navigator.gpu.requestAdapter()).requestDevice({
        requiredLimits:{maxBindGroups:1000}}));
    out.feature = await caught(async () => (await navigator.gpu.requestAdapter()).requestDevice({
        requiredFeatures:['x']}));
    const uncaptured = new Promise(resolve => d.onuncapturederror = e => {
        e.preventDefault();
        resolve([e.error.constructor.name, e.error.message]);
    });
    size();
    out.uncaptured = await uncaptured;
    const lost = d.lost;
    d.destroy();
    out.lost = await lost.then(e => [e.reason, e.message]);
    return out;
}
"""
    prefix = "ComputePassEncoder.endPass failure, m_debugGroupStackSize = 0, isValid = 0, error = "
    failures = {
        **dict.fromkeys(["size", "usage", "mapUsage", "write", "sampler", "uncaptured"], "Validation failure."),
        "texture": "createTexture: descriptor.size.width/height/depth is zero",
        "bind": "GPUDevice.createBindGroup: invalid BindGroupLayout createBindGroup",
        "duplicate": "Binding index is invalid: entry.binding(0) >= maxBindingIndex(1000) || entry binding is duplicated",
        "pipeline": "Compute library failed creation",
        "mismatch": "Shader is incompatible with layout pipeline: variableAddressSpace != entryAddressSpace",
        "override": "override x is used in shader but not provided",
        "encoder": "Invalid CommandEncoder.",
        "dispatch": prefix + "pipeline is not set prior to dispatch",
        "unbound": prefix + "can not find bind group in pipeline for bindGroup index 0",
        "clear": "CommandEncoder::clearBuffer(): offset > buffer.size",
        "stack": "GPUCommandEncoder.finish: encoder stack size '2'",
        "submit": "Command buffer appears twice.",
    }
    expected = {
        **{k: ["GPUValidationError", v] for k, v in failures.items()},
        **dict.fromkeys(["provided", "encoderBefore", "dispatchBefore", "unboundBefore", "finish"]),
        "format": ["TypeError", "GPUDevice.createTexture: Unsupported texture format: bc1-rgba-unorm"],
        "map": ["OperationError", "map async was not successful"],
        "mapScope": "GPUBuffer.mapAsync: (mode & Write) && !(usage & Write)",
        "async": ["GPUPipelineError", "Compute library failed creation", "validation"],
        "limit": ["OperationError", "The operation failed for an operation-specific reason."],
        "feature": ["TypeError", "Type error"],
        "lost": ["destroyed", ""],
    }
    assert both(url, script) == [expected, expected]
