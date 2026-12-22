"""WebCodecs in a Safari session on WebKitGTK."""

import pytest

from lds.runtime import webkit
from tests.integration import test_webkit_safari_apis
from tests.integration.test_webkit_safari_apis import needs, needs_webkit, page
from tests.integration.test_webkit_safari_platform import identity

url = test_webkit_safari_apis.url
pytestmark = [needs_webkit, pytest.mark.skipif(webkit.MAC, reason="GStreamer port")]


@pytest.fixture(params=["mac", "iphone"])
def device(request):
    needs("safari_webcodecs", "0200")
    return identity(request.param)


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
    return JSON.stringify(out);
    """
    result = page(url, script, device=device)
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
        let samples = 0, peak = 0;
        const dec = new AudioDecoder({output(f){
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
        decoded.push([samples,peak]);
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
    for count, peak in result["decoded"]:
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
