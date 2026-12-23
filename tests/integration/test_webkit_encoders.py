"""The streams a page gets from WebCodecs and MediaRecorder: the syntax VideoToolbox (H.264) and libwebrtc's libaom
(AV1) write on Apple's devices, and that decoders take them."""

import base64
import json
import subprocess

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
PLAIN = "video/mp4:avc1 video/mp4:mp4a audio/mp4:mp4a video/webm:vp8 video/webm:vp9"
IPHONE = {"safari_platform": "iphone", "safari272": "ios", "safari27": "ios", "apple_css": "ios"}
RECORDS = {**IPHONE, "media_encode_types": "video/mp4:av01 " + PLAIN}

# A picture whose left half carries the frame's number in 7 squares, encoded, decoded and read again.
ENCODE = """
  const config = %s, count = %d, keys = %s, W = config.width, H = config.height;
  const canvas = document.createElement('canvas'); canvas.width = W; canvas.height = H;
  const g = canvas.getContext('2d', {willReadFrequently: true}), chunks = []; let decoder = null, failed = null;
  const draw = i => { g.fillStyle = '#204060'; g.fillRect(0, 0, W, H);
    for (let k = 0; k < 40; k++) { g.fillStyle = `hsl(${k * 9 + i * 3} 80%% 50%%)`; g.fillRect(W / 2 + (k * 37 + i * 5) %% (W / 2 - 20), k * 9 %% (H - 20), 20, 20); }
    for (let b = 0; b < 7; b++) { g.fillStyle = i >> b & 1 ? '#fff' : '#000'; g.fillRect(b * 40, 40, 40, 40); } };
  const read = () => { let n = 0; for (let b = 0; b < 7; b++) n |= (g.getImageData(b * 40 + 20, 60, 1, 1).data[1] > 128) << b; return n; };
  const encoder = new VideoEncoder({error: e => failed = String(e), output: (c, m) => {
    const bytes = new Uint8Array(c.byteLength); c.copyTo(bytes);
    chunks.push([c.type, c.timestamp, bytes, m?.svc?.temporalLayerId ?? null]); decoder ||= m?.decoderConfig; }});
  encoder.configure(config);
  for (let i = 0; i < count; i++) { draw(i); const f = new VideoFrame(canvas, {timestamp: i * 33333});
    encoder.encode(f, {keyFrame: keys.includes(i)}); f.close(); if (i %% 8 == 7) await new Promise(r => setTimeout(r)); }
  await encoder.flush(); encoder.close();
  const seen = [], frames = [], d = new VideoDecoder({error: e => failed = String(e), output: f => frames.push(f)});
  d.configure(decoder);
  for (const [type, timestamp, data] of chunks) d.decode(new EncodedVideoChunk({type, timestamp, data}));
  await d.flush(); d.close();
  for (const f of frames) { g.drawImage(f, 0, 0); seen.push([Math.round(f.timestamp / 33333), read()]); f.close(); }
  const base64 = b => { let s = ''; for (const x of b) s += String.fromCharCode(x); return btoa(s); };
  return JSON.stringify([failed, decoder.description ? base64(new Uint8Array(decoder.description)) : null, decoder.colorSpace,
    chunks.map(([type, , bytes, layer]) => [type, base64(bytes), layer]), seen]);
"""


# The numbers in some of those pictures: [timestamp's, picture's]
DECODE = """
  const chunks = %s, frames = [], seen = []; let failed = null;
  const canvas = document.createElement('canvas'); canvas.width = 640; canvas.height = 368;
  const g = canvas.getContext('2d', {willReadFrequently: true});
  const read = () => { let n = 0; for (let b = 0; b < 7; b++) n |= (g.getImageData(b * 40 + 20, 60, 1, 1).data[1] > 128) << b; return n; };
  const d = new VideoDecoder({error: e => failed = String(e), output: f => frames.push(f)});
  d.configure({codec: 'av01.0.05M.08', codedWidth: 640, codedHeight: 368});
  for (const [i, type, data] of chunks)
    d.decode(new EncodedVideoChunk({type, timestamp: i * 33333, data: Uint8Array.from(atob(data), c => c.charCodeAt(0))}));
  await d.flush(); d.close();
  for (const f of frames) { g.drawImage(f, 0, 0); seen.push([Math.round(f.timestamp / 33333), read()]); f.close(); }
  return JSON.stringify([failed, seen]);
"""


def encoded(address, config, count=40, keys=(), device=None):
    script = ENCODE % (json.dumps(config), count, json.dumps(list(keys)))
    failed, description, color, chunks, seen = page(address, script, device=device or IPHONE)
    assert failed is None
    assert seen == [[i, i] for i in range(count)]  # every picture, in order
    chunks = [(kind, base64.b64decode(data), layer) for kind, data, layer in chunks]
    return base64.b64decode(description or ""), color, chunks


class Bits:
    """A NAL unit's payload, without its emulation prevention bytes."""

    def __init__(self, unit):
        self.bits = "".join(f"{b:08b}" for b in unit.replace(b"\0\0\3", b"\0\0"))

    def u(self, count):
        value, self.bits = self.bits[:count], self.bits[count:]
        return int(value or "0", 2)

    def ue(self):
        zeros = self.bits.index("1")
        return self.u(2 * zeros + 1) - 1


def units(data):
    while data:
        size = int.from_bytes(data[:4], "big")
        yield data[4 : 4 + size]
        data = data[4 + size :]


def slice_header(unit):
    """nal_unit_type, slice_type, frame_num, idr_pic_id, pic_order_cnt_lsb"""
    bits = Bits(unit)
    kind = bits.u(8) & 31
    assert bits.ue() == 0  # one slice for the picture
    slice_type, _pps, number = bits.ue(), bits.ue(), bits.u(12)
    return kind, slice_type, number, bits.ue() if kind == 5 else None, bits.u(13)


DESCRIPTIONS = {
    "avc1.42001f": "0142c01effe100132742c01e898a1205017d35020202078402113001000428ce3c80",
    "avc1.640028": "0164001effe100142764001eac1314240a02fa6a0404040f0804226001000428ee3cb0fdf8f800",
}
H264 = {"width": 640, "height": 368, "bitrate": 1_000_000, "framerate": 30, "latencyMode": "realtime"}


@pytest.mark.parametrize("codec", DESCRIPTIONS)
def test_h264_has_videotoolboxs_syntax(url, codec):  # noqa: F811
    """Its parameter sets byte for byte, one slice for each picture, 12-bit frame numbers and 13-bit order counts from
    the last key frame on."""
    needs("safari_platform", "0204")
    description, _, chunks = encoded(url, {**H264, "codec": codec, "avc": {"format": "avc"}}, 40, [25])
    assert description.hex() == DESCRIPTIONS[codec]
    headers = [[slice_header(unit) for unit in units(data)] for _, data, _ in chunks]
    assert all(len(h) == 1 for h in headers)
    n = [i if i < 25 else i - 25 for i in range(40)]
    # idr_pic_id, the fourth value, only has to differ between key frames that follow one another
    assert [(*h[0][:3], h[0][4]) for h in headers] == [(1 if x else 5, 0 if x else 2, x, 2 * x) for x in n]
    assert [kind for kind, _, _ in chunks] == ["delta" if x else "key" for x in n]


def test_h264_in_annex_b_repeats_the_parameter_sets(url):  # noqa: F811
    needs("safari_platform", "0204")
    config = {**H264, "codec": "avc1.42001f", "avc": {"format": "annexb"}}
    description, _, chunks = encoded(url, config, 12, [6])
    record = bytes.fromhex(DESCRIPTIONS["avc1.42001f"])
    start, sps, pps = b"\0\0\0\1", record[8:27], record[30:]
    assert description == b""
    for i, (kind, data, _) in enumerate(chunks):
        assert kind == ("key" if i in (0, 6) else "delta")
        assert data.startswith(start + sps + start + pps + start + b"\x25" if kind == "key" else start + b"\x21")


# The temporal delimiter and the sequence header: no color description, none of the tools libwebrtc turns off
AV1_START = "12000a0a0000000cc4ff6f00680232"


def test_av1_has_the_headers_of_libwebrtcs_settings(url):  # noqa: F811
    needs("safari_platform", "0243")
    config = {"codec": "av01.0.05M.08", "width": 640, "height": 368, "bitrate": 1_000_000, "framerate": 30}
    description, color, chunks = encoded(url, config, 20, [12])
    assert description == b""
    assert color == {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709", "fullRange": False}
    assert [kind for kind, _, _ in chunks] == ["key" if i in (0, 12) else "delta" for i in range(20)]
    for kind, data, layer in chunks:
        assert layer is None
        assert data.hex().startswith(AV1_START if kind == "key" else "1200" + "32")


@pytest.mark.parametrize(("mode", "layers"), [("L1T2", [0, 1]), ("L1T3", [0, 2, 1, 2])])
def test_av1_has_temporal_layers(url, mode, layers):  # noqa: F811
    """The pictures of layer 0 alone make a stream."""
    needs("safari_platform", "0243")
    config = {"codec": "av01.0.05M.08", "width": 640, "height": 368, "bitrate": 1_000_000, "scalabilityMode": mode}
    _, _, chunks = encoded(url, config, 16)
    assert [layer for _, _, layer in chunks] == layers * (16 // len(layers))
    for kept in range(max(layers)):
        part = [[i, kind, base64.b64encode(data).decode()] for i, (kind, data, layer) in enumerate(chunks) if layer <= kept]
        failed, seen = page(url, DECODE % json.dumps(part), device=IPHONE)
        assert (failed, seen) == (None, [[i, i] for i, *_ in part]), f"layers up to {kept}"


@pytest.mark.parametrize("more", [{"framerate": 0.5}, {"framerate": 0.5, "scalabilityMode": "L1T3"}, {"bitrate": 2**32}])
def test_av1_needs_a_rate(url, more):  # noqa: F811
    """libwebrtc's encoder has none below a picture a second or at 0 bit/s, and refuses each picture."""
    needs("safari_platform", "0243")
    config = {"codec": "av01.0.05M.08", "width": 320, "height": 240, "bitrate": 1_000_000, **more}
    script = """let failed = null, count = 0; const e = new VideoEncoder({error: x => failed = x.name, output: () => count++});
      e.configure(CONFIG); const c = new OffscreenCanvas(320, 240); c.getContext('2d').fillRect(0, 0, 9, 9);
      const f = new VideoFrame(c, {timestamp: 0}); e.encode(f); f.close(); await e.flush().catch(() => 0);
      return JSON.stringify([failed, count]);"""
    assert page(url, script.replace("CONFIG", json.dumps(config)), device=IPHONE) == ["EncodingError", 0]


RECORD = """
  const [W, H] = [640, 368], canvas = document.createElement('canvas'); canvas.width = W; canvas.height = H;
  const g = canvas.getContext('2d'); let n = 0;
  const timer = setInterval(() => { g.fillStyle = `hsl(${n * 7} 90%% 50%%)`; g.fillRect(0, 0, W, H);
    g.fillStyle = '#fff'; g.fillRect(n++ * 5 %% 600, 100, 40, 40); }, 33);
  const recorder = new MediaRecorder(canvas.captureStream(30), {mimeType: %s}), chunks = [];
  recorder.ondataavailable = e => chunks.push(e.data);
  recorder.start(); await new Promise(r => setTimeout(r, 5200));
  await new Promise(r => { recorder.onstop = r; recorder.stop(); }); clearInterval(timer);
  const bytes = new Uint8Array(await new Blob(chunks).arrayBuffer()); let s = '';
  for (let i = 0; i < bytes.length; i += 32768) s += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return JSON.stringify(btoa(s));
"""


@pytest.mark.parametrize(
    ("asked", "configuration"),
    [
        ("video/mp4", b"avcC" + bytes.fromhex("0142c01effe10013 2742c01e898a1205017d35020202078402113001000428ce3c80")),
        ('video/mp4; codecs="hvc1.1.6.L93.B0"', b"hvcC\x01"),
    ],
)
def test_a_recording_is_written_by_the_same_encoder(url, tmp_path, asked, configuration):  # noqa: F811
    """The configuration record of WebCodecs, a key frame every two seconds, and a file other decoders take."""
    needs("safari_recorder", "0061")
    data = base64.b64decode(page(url, RECORD % repr(asked), device=RECORDS))
    assert configuration in data
    file = tmp_path / "recorded.mp4"
    file.write_bytes(data)
    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v",
        "-show_entries",
        "packet=pts_time,flags",
        "-of",
        "csv=p=0",
    ]
    packets = subprocess.run([*command, str(file)], capture_output=True, text=True, check=True).stdout.split()
    keys = [float(p.split(",")[0]) for p in packets if ",K" in p]
    first = float(packets[0].split(",")[0])
    assert len(packets) > 60
    assert [round((k - first) / 2) for k in keys] == [0, 1, 2] and all(
        abs(k - first - 2 * i) < 0.25 for i, k in enumerate(keys)
    )
    decoded = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(file), "-f", "null", "-"], capture_output=True, text=True, check=True
    )
    assert decoded.stderr == ""
