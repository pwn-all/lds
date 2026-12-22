"""Sample an imported video plane and load the same texel from a compute pass."""

import base64
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_safari_apis import needs, url  # noqa: F401
from tests.integration.test_webkit_safari_gpu import BOTH

pytestmark = pytest.mark.usefixtures("webkit_engine")
DEVICE = {"webgpu": True, "safari_platform": "mac", "safari272": "mac", "safari27": "mac", "external_texture": True}
INVALID = ["InvalidStateError", "GPUDevice.importExternalTexture: Unable to import texture."]
SCRIPT = """
async function run() {
    const a = await navigator.gpu.requestAdapter(), d = await a.requestDevice();
    d.pushErrorScope('validation');
    const layout = d.createBindGroupLayout({entries:[
        {binding:0, visibility:4, externalTexture:{}},
        {binding:1, visibility:4, buffer:{type:'storage'}}
    ]});
    const compute = d.createComputePipeline({
        layout:d.createPipelineLayout({bindGroupLayouts:[layout]}),
        compute:{entryPoint:'cs', module:d.createShaderModule({code:`
            @group(0) @binding(0) var image: texture_external;
            @group(0) @binding(1) var<storage,read_write> output: array<u32>;
            @compute @workgroup_size(1) fn cs() {
                let size = textureDimensions(image);
                output[0] = size.x;
                output[1] = size.y;
                output[2] = pack4x8unorm(textureLoad(image, vec2u(0)));
            }`})}
    });
    const module = d.createShaderModule({code:`
        @group(0) @binding(0) var image: texture_external;
        @group(0) @binding(1) var s: sampler;
        @vertex fn vs(@builtin(vertex_index) i:u32) -> @builtin(position) vec4f {
            let p = array<vec2f,3>(vec2f(-1,-1),vec2f(3,-1),vec2f(-1,3));
            return vec4f(p[i],0,1);
        }
        @fragment fn fs() -> @location(0) vec4f {
            return textureSampleBaseClampToEdge(image,s,vec2f(0.));
        }`});
    const render = d.createRenderPipeline({layout:'auto', vertex:{module,entryPoint:'vs'},
        fragment:{module,entryPoint:'fs',targets:[{format:'rgba8unorm'}]}});
    const sampler = d.createSampler();
    const out = d.createBuffer({size:12,usage:GPUBufferUsage.STORAGE|GPUBufferUsage.COPY_SRC});
    const dst = d.createBuffer({size:16,usage:GPUBufferUsage.MAP_READ|GPUBufferUsage.COPY_DST});
    const target = d.createTexture({size:[1,1], format:'rgba8unorm',
        usage:GPUTextureUsage.RENDER_ATTACHMENT|GPUTextureUsage.COPY_SRC});
    const setup = await d.popErrorScope();
    if (setup) return setup.message;
    const error = source => {
        try { d.importExternalTexture({source}); return null; }
        catch (e) { return [e.name,e.message]; }
    };
    const pixels = async (source, video=false) => {
        d.pushErrorScope('validation');
        const tex = d.importExternalTexture({source});
        const again = d.importExternalTexture({source});
        tex.label = 'first';
        if (video ? tex !== again : tex === again || again.label !== '')
            return 'unexpected repeated import identity or label';
        const cg = d.createBindGroup({layout,entries:[
            {binding:0,resource:tex},{binding:1,resource:{buffer:out}}]});
        const rg = d.createBindGroup({layout:render.getBindGroupLayout(0),entries:[
            {binding:0,resource:again},{binding:1,resource:sampler}]});
        function encode() {
            const e = d.createCommandEncoder();
            const c = e.beginComputePass();
            c.setPipeline(compute); c.setBindGroup(0,cg); c.dispatchWorkgroups(1); c.end();
            const r = e.beginRenderPass({colorAttachments:[{view:target.createView(),
                clearValue:[0,0,0,0],loadOp:'clear',storeOp:'store'}]});
            r.setPipeline(render); r.setBindGroup(0,rg); r.draw(3); r.end();
            e.copyBufferToBuffer(out,0,dst,0,12);
            e.copyTextureToBuffer({texture:target},{buffer:dst,offset:12},[1,1]);
            return e.finish();
        }
        const delayed = encode();
        d.queue.submit([encode()]);
        const validation = await d.popErrorScope();
        if (validation) return validation.message;
        await dst.mapAsync(GPUMapMode.READ);
        const data = dst.getMappedRange();
        const result = {size:[...new Uint32Array(data,0,2)], colors:[...new Uint8Array(data,8)]};
        dst.unmap();
        if (video) await new Promise(resolve=>setTimeout(resolve,50));
        else { source.close(); result.closed = error(source); }
        d.pushErrorScope('validation');
        d.queue.submit([delayed]);
        result.expired = (await d.popErrorScope())?.message;
        return result;
    };
    BODY
}
"""
FRAMES = """
    const samples = [];
    for (const [format,matrix] of [['I420','smpte170m'],['NV12','bt709']]) {
        for (const fullRange of [false,true]) {
            const bytes = new Uint8Array(24).fill(100);
            bytes.set(format==='NV12' ? [100,160,100,160,100,160,100,160] :
                                        [100,100,100,100,160,160,160,160],16);
            samples.push(await pixels(new VideoFrame(bytes,{format,codedWidth:4,codedHeight:4,timestamp:0,
                colorSpace:{matrix,fullRange,primaries:'bt709',transfer:'bt709'}})));
        }
    }
    const bgra = new Uint8Array(80);
    for (let y=0;y<4;y++) for (let x=0;x<4;x++) bgra.set([80,y*40,x*40,255],y*20+4*x);
    samples.push(await pixels(new VideoFrame(bgra,{format:'BGRA',codedWidth:4,codedHeight:4,timestamp:0,
        layout:[{offset:0,stride:20}], visibleRect:{x:1,y:1,width:2,height:3}})));
    return samples;
"""
VIDEO = """
    async function load(url) {
        const el = document.createElement('video');
        el.muted=true; el.preload='auto'; el.playsInline=true;
        document.body.append(el);
        await new Promise((ok,fail)=>{el.onloadeddata=ok; el.onerror=()=>fail(el.error.message); el.src=url;});
        return el;
    }
    const empty = error(document.createElement('video'));
    const blob = new Blob([Uint8Array.from(atob('MEDIA'),c=>c.charCodeAt(0))],{type:'video/mp4'});
    const el = await load(URL.createObjectURL(blob));
    const first = await pixels(el,true), second = await pixels(el,true);
    const cross = error(await load('CROSS'));
    return {empty,cross,first,second};
"""


def check(sample, size, rgba, tolerance=1):
    assert isinstance(sample, dict), sample
    assert sample["size"] == size
    assert sample["colors"] == pytest.approx(rgba * 2, abs=tolerance)
    assert sample["expired"] == "Validation failure."


def test_webcodecs_external_texture(url):  # noqa: F811
    needs("external_texture", "0231")
    result = webkit.run(
        {}, url, action="call_async", script=SCRIPT.replace("BODY", FRAMES) + BOTH, device=DEVICE, timeout_ms=60000
    )
    for samples in json.loads(result["result"]):
        assert isinstance(samples, list) and len(samples) == 5, samples
        # Y=100 Cb=100 Cr=160 through the limited/full 601 and 709 matrices.
        for sample, rgb in zip(samples[:4], ([149, 83, 41], [145, 87, 50], [155, 87, 39], [150, 90, 48]), strict=True):
            check(sample, [4, 4], [*rgb, 255])
            assert sample["closed"] == INVALID
        # WebKit reads a buffer from its layout's offset on, wherever the visible rectangle starts
        check(samples[4], [2, 3], [0, 0, 80, 255])


def video_bytes(tmp_path):
    video = tmp_path / "frame.mp4"
    frame = bytes([100]) * 320 + bytes([160]) * 64
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "16x16", "-r", "2",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
         "-i", "pipe:0", "-c:v", "libx264", "-threads", "1", "-qp", "5", "-colorspace", "bt709",
         "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", "-movflags", "+faststart", video],
        input=frame * 4, check=True, timeout=15,
    )
    return video.read_bytes()


def test_video_external_texture(url, tmp_path):  # noqa: F811
    needs("external_texture", "0231")
    media = video_bytes(tmp_path)

    class Movie(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(media)))
            self.end_headers()
            self.wfile.write(media)

    with ThreadingHTTPServer(("127.0.0.1", 0), Movie) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            movie = VIDEO.replace("MEDIA", base64.b64encode(media).decode()).replace(
                "CROSS", f"http://127.0.0.1:{server.server_port}/frame.mp4"
            )
            script = SCRIPT.replace("BODY", movie) + "return JSON.stringify(await run());"
            result = webkit.run({}, url, action="call_async", script=script, device=DEVICE, timeout_ms=60000)
        finally:
            server.shutdown()
    samples = json.loads(result["result"])
    assert samples["empty"] == INVALID
    assert samples["cross"] == [
        "SecurityError", "GPUDevice.importExternalTexture: Cross origin external videos are not allowed in WebGPU"
    ]
    for key in ("first", "second"):
        check(samples[key], [16, 16], [155, 87, 39, 255], 3)
