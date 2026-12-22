"""WebKit shader diagnostics and device errors in the page and its worker."""

import json

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_safari_apis import needs, url  # noqa: F401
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


def test_media_errors(url):  # noqa: F811
    needs("safari_messages", "0221")
    script = """
    const junk = new Uint8Array(64).fill(7);
    async function fail(doc) {
        const video = doc.createElement('video');
        const blob = URL.createObjectURL(new Blob([junk], {type:'video/mp4'}));
        try {
            const failed = new Promise(resolve => video.onerror = resolve);
            video.src = blob;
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
        await audio.decodeAudioData(junk.buffer).then(() => 'ok', e => [e.name, e.message])]);
    """
    result = webkit.run({}, url, action="call_async", device=DEVICE, timeout_ms=60000, script=script)
    assert json.loads(result["result"]) == [[4, ""], [4, ""], ["EncodingError", "Decoding failed"]]
