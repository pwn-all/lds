"""Safari GPU requests and execution in a page and a dedicated worker."""

import json

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_safari_apis import needs, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
LIMITS = {
    "maxBindGroups": 11,
    "maxBindGroupsPlusVertexBuffers": 30,
    "maxBindingsPerBindGroup": 65535,
    "maxComputeWorkgroupSizeZ": 1024,
    "maxComputeInvocationsPerWorkgroup": 1024,
    "maxDynamicStorageBuffersPerPipelineLayout": 65535,
    "maxDynamicUniformBuffersPerPipelineLayout": 44,
    "maxInterStageShaderVariables": 31,
    "maxSamplersPerShaderStage": 22,
    "maxStorageBuffersPerShaderStage": 44,
    "maxStorageTexturesPerShaderStage": 44,
    "maxUniformBuffersPerShaderStage": 44,
    "maxUniformBufferBindingSize": 1 << 30,
    "maxBufferSize": 1 << 30,
    "maxVertexBufferArrayStride": 65532,
    "maxVertexBuffers": 12,
    "minStorageBufferOffsetAlignment": 32,
    "minUniformBufferOffsetAlignment": 32,
}
BOTH = """
const main = await run();
const source = '(' + run.toString() + ')().then(postMessage.bind(self), e => postMessage(String(e)))';
const worker = new Worker(URL.createObjectURL(new Blob([source], {type:'text/javascript'})));
const other = await new Promise((resolve, reject) => {
    worker.onmessage = e => resolve(e.data);
    worker.onerror = e => reject(e.message);
});
worker.terminate();
return JSON.stringify([main, other]);
"""
GPU = """
async function run() {
    const requiredLimits = LIMITS;
    const requiredFeatures = ['float16-renderable', 'float32-renderable'];
    if (await navigator.gpu.requestAdapter({forceFallbackAdapter:true})) return 'fallback';
    const a = await navigator.gpu.requestAdapter();
    const d = await a.requestDevice({requiredLimits, requiredFeatures});
    for (const obj of [a,d]) {
        for (const [k,v] of Object.entries(requiredLimits)) if (obj.limits[k] !== v) return [k,obj.limits[k]];
        for (const f of requiredFeatures) if (!obj.features.has(f)) return f;
    }
    d.pushErrorScope('validation');
    for (const [format,sampleCount] of [['rgba16float',4],['rgba32float',1]])
        d.createTexture({size:[4,4],format,sampleCount,usage:GPUTextureUsage.RENDER_ATTACHMENT});
    const empty = d.createBindGroupLayout({entries:[]});
    const entries = Array.from({length:44}, (_,i) => ({
        binding:65491+i, visibility:4, buffer:{type:'uniform',hasDynamicOffset:true}
    }));
    entries.push({binding:0,visibility:4,buffer:{type:'storage',hasDynamicOffset:true}});
    const last = d.createBindGroupLayout({entries});
    const layout = d.createPipelineLayout({bindGroupLayouts:[...Array(10).fill(empty),last]});
    const module = d.createShaderModule({code:`
        @group(10) @binding(65534) var<uniform> x:u32;
        @group(10) @binding(0) var<storage,read_write> y:u32;
        @compute @workgroup_size(1,1,1024) fn main(@builtin(local_invocation_index) i:u32) {
            if (i == 1023u) { y = x+i; }
        }`});
    const pipeline = await d.createComputePipelineAsync({layout,compute:{module,entryPoint:'main'}});
    const input = d.createBuffer({size:96,usage:GPUBufferUsage.UNIFORM|GPUBufferUsage.COPY_DST});
    d.queue.writeBuffer(input,64,new Uint32Array([19]));
    const output = d.createBuffer({size:36,usage:GPUBufferUsage.STORAGE|GPUBufferUsage.COPY_SRC});
    const read = d.createBuffer({size:4,usage:GPUBufferUsage.COPY_DST|GPUBufferUsage.MAP_READ});
    const bg = d.createBindGroup({layout:last,entries:entries.map(({binding}) =>
        ({binding,resource:{buffer:binding ? input : output,size:4}}))});
    const enc = d.createCommandEncoder(), pass = enc.beginComputePass();
    pass.setPipeline(pipeline);
    const blank = d.createBindGroup({layout:empty,entries:[]});
    for (let i=0;i<10;i++) pass.setBindGroup(i,blank);
    pass.setBindGroup(10,bg,[...Array(44).fill(32),64]);
    pass.dispatchWorkgroups(1);
    pass.end();
    enc.copyBufferToBuffer(output,32,read,0,4);
    d.queue.submit([enc.finish()]);
    const error = await d.popErrorScope();
    if (error) return error.message;
    await read.mapAsync(GPUMapMode.READ);
    return [new Uint32Array(read.getMappedRange())[0], navigator.gpu.wgslLanguageFeatures.has('subgroup_id')];
}
"""


@pytest.mark.parametrize("modern", [True, False])
def test_gpu_limits(url, modern):  # noqa: F811
    needs("safari_gpu", "0190")
    device = {"webgpu": True, "safari272": "mac" if modern else "ios"}
    if modern:
        device["safari27"] = "mac"
    limits = {**LIMITS, "maxDynamicUniformBuffersPerPipelineLayout": 44 if modern else 65535}
    result = webkit.run(
        {"webgpu_caps": {"limits": limits}},
        url,
        action="call_async",
        script=GPU.replace("LIMITS", json.dumps(limits)) + BOTH,
        timeout_ms=60000,
        device=device,
    )
    assert json.loads(result["result"]) == [[1042, modern]] * 2

GL = """
async function run() {
    const gl = new OffscreenCanvas(4,4).getContext('webgl2');
    const pv = gl.getExtension('WEBGL_compressed_texture_pvrtc');
    const alias = gl.getExtension('WEBKIT_WEBGL_compressed_texture_pvrtc');
    const clip = gl.getExtension('WEBGL_clip_cull_distance');
    const ext = gl.getExtension('WEBGL_provoking_vertex');
    const program = gl.createProgram();
    for (const [type,code] of [[gl.VERTEX_SHADER,`flat out int id;
        void main() { id=gl_VertexID;
            gl_Position=vec4(id==1?3.0:-1.0,id==2?3.0:-1.0,0,1); }`],
        [gl.FRAGMENT_SHADER,`precision highp float; flat in int id; uniform sampler2D t; out vec4 color;
        void main(){color=vec4(texture(t,vec2(0.5)).r,float(id)*0.5,0.0,1.0);}`]]) {
        const s = gl.createShader(type);
        gl.shaderSource(s,'#version 300 es\\n'+code);
        gl.compileShader(s);
        gl.attachShader(program,s);
    }
    gl.linkProgram(program);
    gl.useProgram(program);
    gl.bindTexture(gl.TEXTURE_2D,gl.createTexture());
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.NEAREST);
    const pixels = [];
    for (let format=0x8c00;format<=0x8c03;format++) {
        const data = new Uint32Array(8);
        for (let i=1;i<8;i+=2) data[i]=0x83F0FC00;
        gl.compressedTexImage2D(gl.TEXTURE_2D,0,format,8,8,0,new Uint8Array(data.buffer));
        for (const mode of [ext.FIRST_VERTEX_CONVENTION_WEBGL,ext.LAST_VERTEX_CONVENTION_WEBGL]) {
            ext.provokingVertexWEBGL(mode);
            gl.drawArrays(gl.TRIANGLES,0,3);
            const pixel = new Uint8Array(4);
            gl.readPixels(1,1,1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel);
            pixels.push(pixel[0]>240, pixel[1]>240);
        }
    }
    return [pv===alias,[...gl.getParameter(gl.COMPRESSED_TEXTURE_FORMATS)].filter(x=>x>=0x8c00&&x<=0x8c03),
        gl.getParameter(gl.MAX_ELEMENT_INDEX),gl.getParameter(gl.UNIFORM_BUFFER_OFFSET_ALIGNMENT),
        gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)[1], gl.getParameter(gl.MAX_TEXTURE_LOD_BIAS),
        gl.getParameter(clip.MAX_CULL_DISTANCES_WEBGL), gl.getParameter(clip.MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL),
        pixels,gl.getError()];
}
"""


def test_webgl_formats_and_flat_interpolation(url):  # noqa: F811
    needs("safari_gpu", "0190")
    out = webkit.run(
        {},
        url,
        action="call_async",
        script=GL + BOTH,
        webgl={"workers": True},
        device={"safari272": "ios"},
        timeout_ms=60000,
    )
    expected = [True, list(range(0x8C00, 0x8C04)), 4294967294, 16, 511, 15, 0, 0, [True, False, True, True] * 4, 0]
    assert json.loads(out["result"]) == [expected, expected]

MSL = """
async function run() {
    const gl = new OffscreenCanvas(4,4).getContext('webgl2');
    const ext = gl.getExtension('WEBGL_debug_shaders');
    function translate(type, code) {
        const s = gl.createShader(type);
        gl.shaderSource(s, '#version 300 es\\n' + code);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s,gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s));
        return ext.getTranslatedShaderSource(s);
    }
    async function digest(text) {
        const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
        return [...new Uint8Array(bytes)].map(v => v.toString(16).padStart(2,'0')).join('');
    }
    const v = translate(gl.VERTEX_SHADER,
        'in vec4 p; uniform mat4 m; out vec2 v; void main() { v = p.xy * 0.5 + 0.5; gl_Position = m * p; }');
    const f = translate(gl.FRAGMENT_SHADER,
        'precision mediump float; in vec2 v; uniform sampler2D t; out vec4 o;\\n' +
        'void main() { o = texture(t, v) * vec4(v, sin(v.x * 3.0), 1.0); }');
    const coord = translate(gl.FRAGMENT_SHADER,
        'precision highp float; uniform vec4 base; out vec4 result; void main(){ result = base + vec4(dFdx(gl_FragCoord.x)); }');
    return [await digest(v), await digest(f), coord.includes('ANGLE_flippedFragCoord'),
            coord.includes('ANGLEEmulateAlphaToCoverage'), coord.includes('BaryCoord')];
}
"""


def test_debug_shader_translation(url):  # noqa: F811
    needs("safari_gpu", "0190")
    out = webkit.run(
        {},
        url,
        action="call_async",
        script=MSL + BOTH,
        webgl={"workers": True, "translated_source": "msl"},
        device={"safari272": "mac", "safari27": "mac"},
        timeout_ms=60000,
    )
    expected = [
        "b1381b89c9853746ca8e2bf531ce6b7dacbae5e563c9f41cc3e906de1f06321f",
        "bcdcd45e9740d7e5d414451c0c5426c23a8dc3ff6c9027a200c50cda34e5df9c",
        True,
        True,
        False,
    ]
    assert json.loads(out["result"]) == [expected, expected]

ARITHMETIC = """
async function run() {
    const adapter = await navigator.gpu.requestAdapter(), device = await adapter.requestDevice();
    const module = device.createShaderModule({code:`
        @group(0) @binding(0) var<storage,read_write> bits:array<u32>;
        @group(0) @binding(1) var<uniform> a:vec4f;
        @compute @workgroup_size(1) fn main() {
            bits[0] = bitcast<u32>(fma(a.x,a.x,a.y));
            bits[1] = bitcast<u32>(a.x*a.x+a.y);
            bits[2] = bitcast<u32>(a.w/a.w);
            bits[3] = bitcast<u32>(sqrt(-a.x));
            bits[4] = bitcast<u32>(log(a.w));
            bits[5] = bitcast<u32>(atan2(a.w,a.w));
            bits[6] = bitcast<u32>(tanh(a.x*90.0));
            bits[7] = bitcast<u32>(length(vec3f(a.x,2,3)));
            bits[8] = bitcast<u32>(length(vec3f(a.w)));
            bits[9] = bitcast<u32>(sqrt(a.z));
        }`});
    const pipeline = await device.createComputePipelineAsync({layout:'auto',compute:{module,entryPoint:'main'}});
    const input = device.createBuffer({size:16,usage:GPUBufferUsage.UNIFORM|GPUBufferUsage.COPY_DST});
    const output = device.createBuffer({size:40,usage:GPUBufferUsage.STORAGE|GPUBufferUsage.COPY_SRC});
    const read = device.createBuffer({size:40,usage:GPUBufferUsage.COPY_DST|GPUBufferUsage.MAP_READ});
    device.queue.writeBuffer(input,0,new Float32Array([1+2**-23,-(1+2**-22),4,0]));
    const encoder = device.createCommandEncoder(), pass = encoder.beginComputePass();
    pass.setPipeline(pipeline);
    pass.setBindGroup(0,device.createBindGroup({layout:pipeline.getBindGroupLayout(0),
        entries:[{binding:0,resource:{buffer:output}},{binding:1,resource:{buffer:input}}]}));
    pass.dispatchWorkgroups(1);
    pass.end();
    encoder.copyBufferToBuffer(output,0,read,0,40);
    device.queue.submit([encoder.finish()]);
    await read.mapAsync(GPUMapMode.READ);
    return [...new Uint32Array(read.getMappedRange())];
}
"""


def test_compute_arithmetic(url):  # noqa: F811
    needs("safari_gpu", "0190")
    out = webkit.run(
        {},
        url,
        action="call_async",
        script=ARITHMETIC + BOTH,
        device={"webgpu": True, "safari272": "mac", "safari27": "mac"},
        timeout_ms=60000,
    )
    nan = 0x7FC00000
    expected = [0x28800000, 0, nan, 0, 0xFF800000, nan, nan, 0x406F7750, 0, 0x40000000]
    assert json.loads(out["result"]) == [expected, expected]


POINT = """
async function run() {
    const gl = new OffscreenCanvas(4,4).getContext('webgl2');
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,gl.createBuffer());
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,new Uint32Array([0xfffffffe]),gl.STATIC_DRAW);
    const colors = [];
    for (const precision of ['lowp','mediump','highp']) {
        const prog = gl.createProgram();
        for (const [type,src] of [[gl.VERTEX_SHADER,`
            flat out highp float v;
            void main() {
                v=test();
                gl_PointSize=4.0;
                gl_Position=vec4(0,0,0,1);
                if (uint(gl_VertexID)!=4294967294u) gl_Position.x=4.0;
            }`],[gl.FRAGMENT_SHADER,`
            flat in highp float v;
            out highp vec4 color;
            void main(){ color=vec4(v,test(),0.0,1.0); }`]]) {
            const s=gl.createShader(type);
            gl.shaderSource(s,`#version 300 es
                precision ${precision} float;
                uniform float a, b, k;
                highp float test() { float s=a+exp2(-k); return s-b>0.0 ? 1.0 : 0.0; }
                ` + src);
            gl.compileShader(s);
            gl.attachShader(prog,s);
        }
        gl.linkProgram(prog);
        gl.useProgram(prog);
        gl.uniform1f(gl.getUniformLocation(prog,'a'),1);
        gl.uniform1f(gl.getUniformLocation(prog,'k'),32);
        for (const b of [1,2]) {
            gl.uniform1f(gl.getUniformLocation(prog,'b'),b);
            gl.clear(gl.COLOR_BUFFER_BIT);
            gl.drawElements(gl.POINTS,1,gl.UNSIGNED_INT,0);
            const v=new Uint8Array(4);
            gl.readPixels(1,1,1,1,gl.RGBA,gl.UNSIGNED_BYTE,v);
            colors.push(v[0]>240,v[1]>240);
        }
    }
    return [colors,gl.getError()];
}
"""


def test_maximum_element_index_and_precision(url):  # noqa: F811
    needs("safari_gpu", "0190")
    out = webkit.run(
        {},
        url,
        action="call_async",
        script=POINT + BOTH,
        webgl={"workers": True},
        device={"safari272": "ios"},
        timeout_ms=60000,
    )
    assert json.loads(out["result"]) == [[[True, True, False, False] * 3, 0]] * 2
