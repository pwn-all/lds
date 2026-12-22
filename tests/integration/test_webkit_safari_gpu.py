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
