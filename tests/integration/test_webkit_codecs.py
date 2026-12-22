"""WebCodecs in a Safari session on WebKitGTK."""

import base64
import subprocess

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.integration import test_webkit_safari_apis
from tests.integration.test_webkit_safari_apis import needs, needs_webkit, page
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values

url = test_webkit_safari_apis.url
pytestmark = [needs_webkit, pytest.mark.skipif(webkit.MAC, reason="GStreamer port")]


@pytest.fixture(params=["mac", "iphone"])
def device(request):
    needs("safari_webcodecs", "0200")
    needs("safari_platform", "0131")
    doc, version = (safari_doc(), "27.3") if request.param == "mac" else (iphone_doc(), "27.2")
    return engines.webkit_device(docs_of(with_values(doc, **{"browser.version": version})))


def test_audio_support_and_configure(url, device):
    script = """
    const out = {};
    for (const codec of ["mp3", "flac", "vorbis"]) {
        const cfg = {codec, sampleRate:48000, numberOfChannels:1, bitrate:96000};
        const supported = (await AudioEncoder.isConfigSupported(cfg)).supported;
        const decode = (await AudioDecoder.isConfigSupported(cfg)).supported;
        const failure = await new Promise(resolve => {
            const enc = new AudioEncoder({output(){}, error(e){resolve([e.name,e.message,enc.state])}});
            enc.configure(cfg);
            enc.flush().then(() => resolve("success"), () => {});
        });
        out[codec] = [supported, decode, failure];
    }
    // Minimal FLAC stream marker and last STREAMINFO block, mono 48 kHz 16-bit.
    const description = new Uint8Array(42);
    description.set([102,76,97,67,128,0,0,34,16,0,16,0]);
    description.set([11,184,0,240],18);
    out.withHeader = (await AudioDecoder.isConfigSupported({
        codec:"flac",sampleRate:48000,numberOfChannels:1,description
    })).supported;
    return JSON.stringify(out);
    """
    result = page(url, script, device=device)
    assert result["withHeader"]
    for codec, label in (("flac", "FLAC"), ("mp3", "MP3"), ("vorbis", "Vorbis")):
        message = f"AudioEncoder initialization failed with error: {label} encoding is not supported"
        assert result[codec] == [False, codec == "mp3", ["NotSupportedError", message, "closed"]]


@pytest.mark.parametrize("codec", ["mp4a.40.2", "mp4a.40.5", "opus"])
def test_audio_round_trip(url, device, codec):
    script = """
    const cfg = {codec: CODEC, sampleRate:48000, numberOfChannels:1, bitrate:96000};
    const chunks = [], errors = [];
    let meta;
    const error = e => errors.push(String(e));
    const enc = new AudioEncoder({output(c,m){chunks.push(c); meta ??= m.decoderConfig}, error});
    enc.configure(cfg);
    const data = Float32Array.from({length:12000}, (_,i) => .4*Math.sin(i*.0523)+.2*Math.sin(i*.31+i*i*1e-6));
    const frame = new AudioData({...cfg, format:"f32-planar", numberOfFrames:data.length, timestamp:0, data});
    enc.encode(frame);
    frame.close();
    await enc.flush();
    enc.close();
    const desc = new Uint8Array(meta.description);
    const decoded = [];
    for (const description of cfg.codec === "opus" ? [desc] : [desc, desc.slice(31,33)]) {
        let samples = 0, peak = 0, format;
        const dec = new AudioDecoder({output(f){
            format ??= f.format;
            const pcm = new Float32Array(f.numberOfFrames);
            f.copyTo(pcm, {planeIndex:0, format:"f32-planar"});
            samples += f.numberOfFrames;
            for (const v of pcm) peak = Math.max(peak,Math.abs(v));
            f.close();
        },error});
        dec.configure({...meta, description});
        for (const chunk of chunks) dec.decode(chunk);
        await dec.flush();
        dec.close();
        decoded.push([samples,peak,format]);
    }
    return JSON.stringify({desc:Array.from(desc),decoded,errors,
        packets:chunks.map(c=>[c.byteLength,c.timestamp,c.duration])});
    """
    result = page(url, script.replace("CODEC", repr(codec)), device=device)
    assert not result["errors"]
    desc = bytes(result["desc"]).hex()
    if codec == "opus":
        assert desc == "4f707573486561640101380180bb0000000000"
    else:
        assert desc == "038080802200000004808080144014001800000000000000000005808080021188068080800102"
    for count, peak, sample_format in result["decoded"]:
        assert sample_format == "f32"
        assert count >= 11000 and 0.3 < peak < 1.1, result
    packets = result["packets"]
    if codec == "opus":
        assert len(packets) == 13
        frames = 960
    else:
        assert len(packets) == 14
        assert packets[0][0] == 4
        frames = 1024
    for i, (_, pts, duration) in enumerate(packets):
        assert (pts, duration) == (i * frames * 1000000 // 48000, frames * 1000000 // 48000)


VIDEO = """
const codec = CODEC, width = 640, height = 368;
const cfg = {codec,width,height,bitrate:1000000,framerate:30,latencyMode:"realtime"};
if (codec.startsWith("avc")) cfg.avc = {format:FORMAT};
const c = document.createElement("canvas");
c.width=width; c.height=height;
const g = c.getContext("2d",{willReadFrequently:true});
for(let x=0;x<width;x++){
    const r=Math.floor(255*x/(width-1));
    g.fillStyle="rgb("+r+","+(255-r)+","+((r+128)%256)+")";
    g.fillRect(x,0,1,height);
}
const ref=g.getImageData(0,0,width,1).data;
const chunks=[],errors=[],queue=[],dequeue=[];
let meta;
const error=e=>errors.push(String(e));
const enc=new VideoEncoder({output(c,m){chunks.push(c);meta ??= m.decoderConfig},error});
enc.ondequeue=()=>dequeue.push(enc.encodeQueueSize);
enc.configure(cfg);
for(let i=0;i<18;i++){
    const frame=new VideoFrame(c,{timestamp:i*33333,duration:33333});
    enc.encode(frame);
    queue.push(enc.encodeQueueSize);
    frame.close();
}
await enc.flush();
enc.close();
const frames=[];
const dec=new VideoDecoder({output(f){frames.push(f)},error});
dec.configure(meta);
for(const chunk of chunks) dec.decode(chunk);
await dec.flush();
dec.close();
const f=frames[0], size=f.allocationSize(), data=new Uint8Array(size);
const layout=await f.copyTo(data);
g.clearRect(0,0,width,height);
g.drawImage(f,0,0);
const pixels=g.getImageData(0,100,width,1).data;
const mae=pixels.reduce((s,v,i)=>s+Math.abs(v-ref[i]),0)/(3*width);
const bytes=chunks.map(c=>{const b=new Uint8Array(c.byteLength);c.copyTo(b);return [...b]});
const out={errors,queue,dequeue,desc:meta.description ? Array.from(new Uint8Array(meta.description)) : null,
    color:meta.colorSpace,bytes,types:chunks.map(c=>c.type),pts:chunks.map(c=>c.timestamp),
    format:f.format,decoded:frames.length,space:f.colorSpace.toJSON(),layout,size,mae,
    y:data[0],uv:Array.from(data.slice(width*height,width*height+2))};
frames.forEach(f=>f.close());
return JSON.stringify(out);
"""


@pytest.mark.parametrize(
    "codec", ["avc1.42001f", "avc1.640028", "hvc1.1.6.L93.B0", "vp8", "vp09.00.31.08", "av01.0.05M.08"]
)
def test_video_round_trip(url, device, codec):
    result = page(url, VIDEO.replace("CODEC", repr(codec)).replace("FORMAT", "'avc'"), device=device)
    chunks = [bytes(b) for b in result.pop("bytes")]
    assert not result["errors"], result
    assert result["queue"] == list(range(1, 19))
    assert result["dequeue"] and result["dequeue"][-1] == 0
    assert result["pts"] == [i * 33333 for i in range(18)]
    assert result["decoded"] == len(chunks) == 18
    full = codec.startswith(("avc", "hvc"))
    assert result["color"] == {
        "primaries": "bt709",
        "transfer": "iec61966-2-1" if full else "bt709",
        "matrix": "bt709",
        "fullRange": full,
    }
    assert result["format"] == "NV12"
    assert result["size"] == 640 * 368 * 3 // 2
    assert result["layout"] == [{"offset": 0, "stride": 640}, {"offset": 640 * 368, "stride": 640}]
    assert result["space"] == result["color"]
    assert result["mae"] < 9, result
    # RGB(0,255,128) converted to Rec.709 at full and video range.
    assert [result["y"], *result["uv"]] == pytest.approx([192, 94, 6] if full else [181, 98, 21], abs=8)
    if codec == "vp8":
        assert result["desc"] is None
    if codec.startswith("vp09"):
        assert chunks[0][:9].hex() == "824983424027f016f4"
    if codec.startswith("avc"):
        desc = bytes(result["desc"])
        high = codec == "avc1.640028"
        assert desc[:6].hex() == ("0164001effe1" if high else "0142c01effe1")
        assert desc[8] == 0x27
        assert desc.endswith(bytes.fromhex("01000428ee3cb0fdf8f800" if high else "01000428ce3c80"))
        assert result["types"] == ["key"] + ["delta"] * 17
        for i, chunk in enumerate(chunks):
            assert int.from_bytes(chunk[:4], "big") == len(chunk) - 4
            assert chunk[4] == (0x25 if not i else 0x21)
    if codec.startswith("hvc"):
        mac = device["safari_platform"] == "mac"
        desc = bytes(result["desc"])
        assert desc[:23].hex() == (
            "012160000000b000000000003ff000fcfdf8f800000f03"
            if mac
            else "010160000000b000000000003ff000fcfdf8f800000b03"
        )
        offset = 23
        for tag in (0xA0, 0xA1, 0xA2):
            assert desc[offset : offset + 3] == bytes([tag, 0, 1])
            offset += 5 + int.from_bytes(desc[offset + 3 : offset + 5], "big")
        assert offset == len(desc)
        assert result["types"] == ["key"] + ["delta"] * 17
        for i, chunk in enumerate(chunks):
            assert b"x265" not in chunk
            types = []
            while chunk:
                length = int.from_bytes(chunk[:4], "big")
                assert 2 <= length <= len(chunk) - 4
                types.append((chunk[4] >> 1) & 63)
                chunk = chunk[length + 4 :]
            if i:
                assert len(types) == 1 and types[0] < 16
            else:
                assert types == ([19] if mac else [39, 20])


def test_annex_b_parameter_sets(url, device):
    result = page(url, VIDEO.replace("CODEC", "'avc1.640028'").replace("FORMAT", "'annexb'"), device=device)
    chunks = [bytes(b) for b in result.pop("bytes")]
    assert result["desc"] is None and not result["errors"]
    assert result["decoded"] == 18
    for i, chunk in enumerate(chunks):
        prefix, *nals = chunk.split(b"\0\0\0\1")
        assert not prefix
        assert [nal[0] for nal in nals] == ([0x27, 0x28, 0x25] if not i else [0x21])


def test_video_element_and_explicit_planes(url, device):
    clip = subprocess.check_output(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=64x48:d=0.3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
        ]
    )
    script = """
    const v = document.querySelector("video");
    v.muted = true;
    await new Promise((resolve,reject) => {
        v.onloadeddata=resolve; v.onerror=()=>reject(v.error.message);
        v.src="data:video/mp4;base64,CLIP"; v.load();
    });
    const frame = new VideoFrame(v);
    async function inspect(f) {
        const buf = new Uint8Array(f.allocationSize());
        const planes = await f.copyTo(buf);
        const info = [f.format, buf.length, planes.map(p=>p.stride)];
        f.close();
        return info;
    }
    const raw = new VideoFrame(new Uint8Array(4608),{format:"I420",codedWidth:64,codedHeight:48,timestamp:0});
    return JSON.stringify([await inspect(frame), await inspect(raw)]);
    """
    result = page(url, script.replace("CLIP", base64.b64encode(clip).decode()), device=device)
    assert result == [["NV12", 4608, [64, 64]], ["I420", 4608, [64, 32, 32]]]


def test_decoder_support_without_container_codec_entries(url, device):
    script = """
    const cfg = {sampleRate:48000, numberOfChannels:1};
    const mp3 = await AudioDecoder.isConfigSupported({...cfg,codec:"mp3"});
    const vp9 = await VideoDecoder.isConfigSupported({codec:"vp09.00.31.08"});
    return JSON.stringify([mp3.supported,vp9.supported,document.createElement("video").canPlayType("video/webm")]);
    """
    sparse = {**device, "media_types": "audio/mp3 video/mp4:avc1"}
    assert page(url, script, device=sparse) == [True, True, ""]


def test_video_configuration_errors(url, device):
    script = """
    const results = [];
    for(const cfg of [{codec:"unknown",width:64,height:48},{codec:"avc1.42001f",width:63,height:48}]) {
        const supported = (await VideoEncoder.isConfigSupported(cfg)).supported;
        results.push(await new Promise(resolve=>{
            const enc = new VideoEncoder({output(){},error(e){resolve([supported,e.name,e.message,enc.state])}});
            enc.configure(cfg);
            enc.flush().then(()=>resolve("success"),()=>{});
        }));
    }
    return JSON.stringify(results);
    """
    assert page(url, script, device=device) == [
        [False, "NotSupportedError", "Codec is not supported", "closed"],
        [False, "NotSupportedError", "H264 only supports even sized frames", "closed"],
    ]


def test_audio_support_in_window_frame_and_worker(url, device):
    script = """
    async function supports(w) {
        return (await w.AudioEncoder.isConfigSupported({codec:"flac",sampleRate:48000,numberOfChannels:1})).supported;
    }
    const frame = document.body.appendChild(document.createElement("iframe"));
    const code = supports.toString() + ";supports(self).then(v=>postMessage(v))";
    const workerURL = URL.createObjectURL(new Blob([code], {type:"text/javascript"}));
    const worker = new Worker(workerURL);
    const inWorker = await new Promise((resolve,reject)=>{
        worker.onmessage = e=>resolve(e.data); worker.onerror = reject;
    });
    worker.terminate();
    URL.revokeObjectURL(workerURL);
    return JSON.stringify([await supports(window),await supports(frame.contentWindow),inWorker]);
    """
    assert page(url, script, device=device) == [False, False, False]


def test_stock_audio_encoder_support(url):
    needs("safari_webcodecs", "0200")
    script = """
    const cfg = {sampleRate:48000,numberOfChannels:1,bitrate:96000};
    return JSON.stringify(await Promise.all(["mp3","flac"].map(async codec=>
        (await AudioEncoder.isConfigSupported({...cfg,codec})).supported)));
    """
    assert page(url, script) == [True, True]


def test_audio_packet_clock_and_channel_configuration(url, device):
    script = """
    const out = [];
    for (const codec of ["mp4a.40.2","opus"]) {
        const chunks = [], errors = [], sampleRate = codec === "opus" ? 48000 : 44100;
        const cfg = {codec,sampleRate,numberOfChannels:2,bitrate:128000};
        if (codec === "opus") cfg.opus = {frameDuration:2500};
        let meta;
        const enc = new AudioEncoder({
            output(c,m){ chunks.push([c.timestamp,c.duration]); meta ??= m.decoderConfig; },
            error(e){ errors.push(String(e)); }
        });
        enc.configure(cfg);
        const frame = new AudioData({...cfg,format:"f32",numberOfFrames:4096,
            timestamp:123000,data:new Float32Array(8192)});
        enc.encode(frame); frame.close();
        await enc.flush();
        enc.close();
        out.push([chunks.slice(0,3),Array.from(new Uint8Array(meta.description)),errors]);
    }
    return JSON.stringify(out);
    """
    aac, opus = page(url, script, device=device)
    assert aac[2] == opus[2] == []
    assert bytes(aac[1])[31:33] == bytes.fromhex("1210")
    assert aac[0] == [[123000 + i * 1024000000 // 44100, 1024000000 // 44100] for i in range(3)]
    assert opus[0] == [[123000 + i * 2500, 2500] for i in range(3)]


def test_yuv_input_color_and_key_frame_interval(url, device):
    script = """
    const width=640, height=368;
    const colorSpace={primaries:"bt709",transfer:"bt709",matrix:"bt709",fullRange:false};
    const data = new Uint8Array(width*height*3/2).fill(128);
    const errors=[], packets=[];
    let meta;
    const enc = new VideoEncoder({
        output(c,m){packets.push([c.timestamp,c.type]); meta ??= m.decoderConfig},
        error(e){errors.push(String(e))}
    });
    enc.configure({codec:"avc1.640028",width,height,framerate:30,bitrate:1000000,latencyMode:"realtime"});
    for (const timestamp of [0,1000000,239000000,240000000,241000000]) {
        const frame = new VideoFrame(data,{format:"I420",codedWidth:width,codedHeight:height,timestamp,colorSpace});
        enc.encode(frame);
        frame.close();
    }
    await enc.flush();
    enc.close();
    return JSON.stringify([meta.colorSpace,packets,errors]);
    """
    space, packets, errors = page(url, script, device=device)
    assert not errors
    assert space == {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709", "fullRange": False}
    assert packets == [[0, "key"], [1000000, "delta"], [239000000, "delta"], [240000000, "key"], [241000000, "delta"]]
