"""Shared page and worker exercises for both software WebGPU paths."""

SUBGROUPS = """
async function run() {
    const a = await navigator.gpu.requestAdapter();
    const d = await a.requestDevice({requiredFeatures:['subgroups']});
    d.pushErrorScope('validation');
    const module = d.createShaderModule({code:`
        enable subgroups;
        diagnostic(off, subgroup_uniformity);
        @group(0) @binding(0) var<storage, read_write> out:array<u32>;
        var<workgroup> data:array<u32,135>;
        var<workgroup> ready:atomic<u32>;
        @compute @workgroup_size(135)
        fn main(@builtin(local_invocation_index) j:u32, @builtin(global_invocation_id) g:vec3u,
                @builtin(subgroup_size) n:u32, @builtin(subgroup_invocation_id) lane:u32,
                @builtin(subgroup_id) id:u32, @builtin(num_subgroups) count:u32) {
            let base=g.x*13;
            data[j]=g.x;
            workgroupBarrier();
            // Bound the wait so a failure to schedule the second subgroup
            // returns a wrong value even without a test timeout.
            if (id==1) {
                atomicStore(&ready,subgroupAdd(1u));
            } else if (id==0) {
                for (var spin=0u;spin<16u;spin++) {
                    if (atomicLoad(&ready)>0) { break; }
                }
                out[base+12]=atomicLoad(&ready);
            }
            out[base]=n;
            out[base+1]=lane;
            out[base+2]=id;
            out[base+3]=count;
            out[base+4]=data[134-j];
            out[base+5]=subgroupShuffle(g.x,0);
            if ((lane%5)==1) {
                out[base+6]=subgroupInclusiveAdd(lane);
                out[base+7]=subgroupBroadcastFirst(lane);
                out[base+8]=subgroupBallot(true)[lane/32];
                out[base+9]=select(0u,1u,subgroupElect());
            }
            var sum=0u;
            for(var k=0u;k<lane%7;k++) { sum+=subgroupAdd(1u); }
            out[base+10]=sum;
            workgroupBarrier();
            out[base+11]=subgroupAdd(1u);
        }`});
    const p = await d.createComputePipelineAsync({layout:'auto',compute:{module,entryPoint:'main'}});
    const size = 135*3*13*4;
    const b = d.createBuffer({size,usage:GPUBufferUsage.STORAGE|GPUBufferUsage.COPY_SRC});
    const read = d.createBuffer({size,usage:GPUBufferUsage.MAP_READ|GPUBufferUsage.COPY_DST});
    const enc = d.createCommandEncoder(), pass = enc.beginComputePass();
    pass.setPipeline(p);
    pass.setBindGroup(0,d.createBindGroup({layout:p.getBindGroupLayout(0),entries:[{binding:0,resource:{buffer:b}}]}));
    pass.dispatchWorkgroups(3);
    pass.end();
    enc.copyBufferToBuffer(b,0,read,0,size);
    d.queue.submit([enc.finish()]);
    const err = await d.popErrorScope();
    if (err) return err.message;
    await read.mapAsync(GPUMapMode.READ);
    return [[a.info.subgroupMinSize,a.info.subgroupMaxSize],Array.from(new Uint32Array(read.getMappedRange()))];
}
"""


def expected_subgroups(lo, hi):
    n = lo * 2 if lo * 2 <= hi else lo
    words = []
    for g in range(135 * 3):
        j = g % 135
        lane = j % n
        size = min(n, 135 - j + lane)
        words.extend([n, lane, j // n, (134 + n) // n, g - 2 * j + 134, g - lane])
        if lane % 5 == 1:
            bits = sum(1 << (i % 32) for i in range(1, size, 5) if i // 32 == lane // 32)
            words.extend([sum(range(1, lane + 1, 5)), 1, bits, int(lane == 1)])
        else:
            words.extend([0] * 4)
        words.extend([sum(min(i % 7, lane % 7) for i in range(size)), size])
        words.append(min(n, 135 - n) if j < n else 0)
    return [[lo, hi], words]

BUFFERS = """
async function run() {
    const a = await navigator.gpu.requestAdapter();
    const keys = ['maxBufferSize','maxStorageBufferBindingSize','maxUniformBufferBindingSize'];
    const limits = Object.fromEntries(keys.map(k=>[k,a.limits[k]]));
    const d = await a.requestDevice({requiredLimits:limits});
    const out = [keys.map(k=>a.limits[k]),keys.map(k=>d.limits[k])];
    for (const usage of [GPUBufferUsage.STORAGE,GPUBufferUsage.UNIFORM,GPUBufferUsage.VERTEX]) {
        const size = limits.maxBufferSize;
        d.pushErrorScope('out-of-memory');
        d.createBuffer({size,usage});
        out.push((await d.popErrorScope()) instanceof GPUOutOfMemoryError);
        try { d.createBuffer({size,usage,mappedAtCreation:true}); out.push(false); }
        catch (e) { out.push(e instanceof RangeError); }
    }
    const b = d.createBuffer({size:4,usage:GPUBufferUsage.COPY_DST|GPUBufferUsage.MAP_READ});
    d.queue.writeBuffer(b,0,new Uint32Array([123]));
    await b.mapAsync(GPUMapMode.READ);
    out.push(new Uint32Array(b.getMappedRange())[0]);
    return out;
}
"""

FRAGMENT = """
async function run() {
    const a = await navigator.gpu.requestAdapter();
    const d = await a.requestDevice({requiredFeatures:['subgroups']});
    const module = d.createShaderModule({code:`
        enable subgroups;
        @vertex fn vs(@builtin(vertex_index) i:u32)->@builtin(position) vec4f {
            return vec4f(array(vec2f(-1,-1),vec2f(3,-1),vec2f(-1,3))[i],0,1);
        }
        @fragment fn fs(@builtin(subgroup_size) n:u32,
                        @builtin(subgroup_invocation_id) lane:u32)->@location(0) vec4u {
            return vec4u(n,lane,subgroupBallot(true).x,subgroupAdd(1u)*10u+quadSwapX(lane));
        }`});
    const format = 'rgba32uint';
    const p = await d.createRenderPipelineAsync({layout:'auto',vertex:{module,entryPoint:'vs'},
        fragment:{module,entryPoint:'fs',targets:[{format}]}});
    const pixels = [];
    for (const side of [1,2]) {
        const texture = d.createTexture({format,size:[side,side],
            usage:GPUTextureUsage.RENDER_ATTACHMENT|GPUTextureUsage.COPY_SRC});
        const buffer = d.createBuffer({size:side*256,usage:GPUBufferUsage.COPY_DST|GPUBufferUsage.MAP_READ});
        const enc = d.createCommandEncoder();
        const pass = enc.beginRenderPass({colorAttachments:[{view:texture.createView(),loadOp:'clear',
            clearValue:[0,0,0,0],storeOp:'store'}]});
        pass.setPipeline(p);
        pass.draw(3);
        pass.end();
        enc.copyTextureToBuffer({texture},{buffer,bytesPerRow:256},[side,side]);
        d.queue.submit([enc.finish()]);
        await buffer.mapAsync(GPUMapMode.READ);
        const data = new Uint32Array(buffer.getMappedRange());
        for (let j=0;j<side;j++) pixels.push(...data.slice(j*64,j*64+4*side));
    }
    return pixels;
}
"""


def expected_fragments(n):
    return [word for lane in (0, 0, 1, 2, 3) for word in (n, lane, 15, 40 + (lane ^ 1))]
