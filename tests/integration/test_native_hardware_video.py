"""The hardware video of a presented device in the LDS Chromium build (patches 0194 and 0195), through real profiles:
WebCodecs and MediaRecorder write the H.264 of the device's encoder and not the software encoder's, every picture of it
decodes, decoded frames have the format of the device's decoder, and HEVC is encoded where the device does it (patch
0196). Needs a build installed by native/chromium/build.sh with patch 0194 (LDS_NATIVE_CHROME selects it); runs as a
regular user."""

import base64
import json
import subprocess
from typing import Any

import pytest

from lds.runtime import control
from tests.integration.test_native_platform_media import (  # noqa: F401
    MANIFEST,
    PHONE,
    identity,
    page,
    run,
    settings,
    start,
)
from tests.integration.test_webkit_encoders import ENCODE, H264, Bits, units

pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not {"hardware_video", "hardware_frames"} <= set(MANIFEST.get("features", [])),
        reason="no LDS Chromium build with patches 0194 and 0195",
    ),
]

ALL_SIZES = "1" * 8
MAC_GRID = {f"{way}/{codec}": ALL_SIZES for way in ("hw_encode", "hw_decode") for codec in ("h264", "hevc")}
PHONE_GRID = {
    f"{way}/{codec}": ALL_SIZES for way in ("hw_encode", "hw_decode") for codec in ("h264", "hevc", "vp8", "vp9", "av1")
}
# What VideoToolbox on Apple silicon and Google Tensor's encoder give for a 640x368 canvas
DESCRIPTIONS = {
    ("macos", "avc1.42001f"): "0142001effe100132742001e898a1205017d37010d01078402113001000428ce3c80",
    ("macos", "avc1.640028"): "0164001effe100142764001eac1314240a02fa6e021a020f0804226001000428ee3cb0fdf8f800",
    ("android", "avc1.42001f"): "0142001effe100106742001eda0280be9b80808083c50aa801000468ce0d88",
    ("android", "avc1.640028"): "0164001effe100116764001eacb405017d37010101078a155001000468ee0d8bfdf8f800",
}


def device(platform: str) -> dict[str, Any]:
    android = platform == "android"
    return {**identity(platform), **(PHONE if android else {}), "media_grid": PHONE_GRID if android else MAC_GRID}


@pytest.fixture
async def browser(api, container, page, request):  # noqa: F811
    p, sock = await start(api, container, device(request.param))
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        yield request.param, sock
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def encoded(sock, config, count=40, keys=(), hardware="prefer-hardware"):
    script = ENCODE % (json.dumps({**config, "hardwareAcceleration": hardware}), count, json.dumps(list(keys)))
    failed, description, _, chunks, seen = json.loads(await run(sock, "(async () => {" + script + "})()"))
    assert failed is None
    assert seen == [[i, i] for i in range(count)]  # every picture, in order
    return base64.b64decode(description or ""), [(kind, base64.b64decode(b), layer) for kind, b, layer in chunks]


def slice_header(unit, platform):
    """nal_ref_idc, nal_unit_type, slice_type, frame_num, idr_pic_id, pic_order_cnt_lsb"""
    mac, bits = platform == "macos", Bits(unit)
    reference, kind = bits.u(3), bits.u(5)
    assert bits.ue() == 0  # one slice for the picture
    slice_type, pps, number = bits.ue(), bits.ue(), bits.u(12 if mac else 4)
    assert pps == 0
    return reference, kind, slice_type, number, bits.ue() if kind == 5 else None, bits.u(13) if mac else None


async def ffmpeg(data: bytes, tmp_path, kind: str) -> tuple[int, str]:
    """How many pictures FFmpeg takes out of a stream, and what it says about them."""
    file = tmp_path / f"stream.{kind}"
    file.write_bytes(data)
    command = ["ffmpeg", "-v", "warning", "-i", str(file), "-map", "0:v", "-f", "framemd5", "-"]
    r = subprocess.run(command, capture_output=True, text=True, check=True)
    return sum(not line.startswith("#") for line in r.stdout.splitlines()), r.stderr


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
@pytest.mark.parametrize("codec", ["avc1.42001f", "avc1.4d001f", "avc1.640028"])
async def test_h264_has_the_syntax_of_the_devices_encoder(browser, codec, tmp_path):
    platform, sock = browser
    mac = platform == "macos"
    description, chunks = await encoded(sock, {**H264, "codec": codec, "avc": {"format": "avc"}}, 40, [25])
    if codec != "avc1.4d001f":
        assert description.hex() == DESCRIPTIONS[platform, codec]
    headers = [[slice_header(unit, platform) for unit in units(data)] for _, data, _ in chunks]
    assert all(len(h) == 1 for h in headers)
    n = [i if i < 25 else i - 25 for i in range(40)]
    assert [h[0][1:4] for h in headers] == [(1 if x else 5, 0 if x else 2, x if mac else x % 16) for x in n]
    assert [h[0][0] for h in headers] == [1 if mac else 3] * 40
    keys = [headers[i][0][4] for i in (0, 25)]
    assert keys[0] == (0 if mac else 1) and keys[1] != keys[0]
    if mac:
        assert [h[0][5] for h in headers] == [2 * x for x in n]

    _, software = await encoded(sock, {**H264, "codec": codec, "avc": {"format": "avc"}}, 12, (), "prefer-software")
    assert [data for _, data, _ in software] != [data for _, data, _ in chunks[:12]]
    record = description
    start, sps = b"\0\0\0\1", record[8 : 8 + record[7]]
    pps = record[8 + record[7] + 3 :][: record[8 + record[7] + 2]]
    stream = b"".join(
        (start + sps + start + pps if kind == "key" else b"") + b"".join(start + unit for unit in units(data))
        for kind, data, _ in chunks
    )
    assert await ffmpeg(stream, tmp_path, "h264") == (40, "")


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
async def test_h264_in_annex_b_repeats_the_parameter_sets(browser):
    platform, sock = browser
    config = {**H264, "codec": "avc1.42001f", "avc": {"format": "annexb"}}
    description, chunks = await encoded(sock, config, 12, [6])
    record = bytes.fromhex(DESCRIPTIONS[platform, "avc1.42001f"])
    size = record[7]
    start, sps, pps = b"\0\0\0\1", record[8 : 8 + size], record[8 + size + 3 :]
    assert description == b""
    for i, (kind, data, _) in enumerate(chunks):
        assert kind == ("key" if i in (0, 6) else "delta")
        assert kind != "key" or data.startswith(start + sps + start + pps + start)


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
@pytest.mark.parametrize(("mode", "layers"), [("L1T2", [0, 1]), ("L1T3", [0, 2, 1, 2])])
@pytest.mark.parametrize("codec", ["avc1.42001f", "avc1.640028"])
async def test_the_layers_of_the_hardware(browser, codec, mode, layers, tmp_path):
    """A Mac's encoder has two temporal layers and a Tensor's three; the software encoder has the rest. Layer 0 alone
    is a stream."""
    platform, sock = browser
    config = {**H264, "codec": codec, "scalabilityMode": mode, "avc": {"format": "annexb"}}
    asked = json.dumps({**config, "hardwareAcceleration": "prefer-hardware"})
    supported = await run(sock, f"VideoEncoder.isConfigSupported({asked}).then(r => r.supported)")
    assert supported is (platform == "android" or mode == "L1T2")
    _, chunks = await encoded(sock, config, 24, [13], "no-preference")
    assert [layer for _, _, layer in chunks[:13]] == (layers * 7)[:13]
    base = b"".join(data for _, data, layer in chunks if not layer)
    assert await ffmpeg(base, tmp_path, "h264") == (sum(not layer for _, _, layer in chunks), "")


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
async def test_a_macs_encoder_takes_a_quantizer_for_each_picture(browser):
    platform, sock = browser
    config = {**H264, "codec": "avc1.42001f", "bitrateMode": "quantizer"}
    script = """(async () => {
      const config = CONFIG, out = [], sizes = [];
      for (const hardwareAcceleration of ['prefer-hardware', 'no-preference', 'prefer-software'])
        out.push((await VideoEncoder.isConfigSupported({...config, hardwareAcceleration})).supported);
      if (!out[0]) return [out];
      const c = Object.assign(document.createElement('canvas'), {width: 640, height: 368}), g = c.getContext('2d');
      let failed = null;
      const e = new VideoEncoder({error: x => failed = String(x), output: chunk => sizes.push(chunk.byteLength)});
      e.configure({...config, hardwareAcceleration: 'prefer-hardware'});
      for (let i = 0; i < 12; i++) {
        for (let k = 0; k < 400; k++) { g.fillStyle = `hsl(${k * 31 + i * 7} 70% 50%)`; g.fillRect(k * 53 % 640, k * 29 % 368, 30, 20); }
        const f = new VideoFrame(c, {timestamp: i * 33333}); e.encode(f, {keyFrame: true, avc: {quantizer: i < 6 ? 18 : 44}}); f.close(); }
      await e.flush(); return [out, sizes, failed];
    })()"""
    supported, *rest = await run(sock, script.replace("CONFIG", json.dumps(config)))
    assert supported == ([True, True, False] if platform == "macos" else [False] * 3)
    if platform == "macos":
        sizes, failed = rest
        assert failed is None and len(sizes) == 12 and min(sizes[:6]) > 3 * max(sizes[6:]), sizes


@pytest.mark.parametrize("browser", ["android"], indirect=True)
@pytest.mark.parametrize("codec", ["vp8", "vp09.00.31.08", "av01.0.05M.08"])
async def test_the_phones_other_encoders_are_not_the_software_ones(browser, codec):
    _, sock = browser
    config = {**H264, "codec": codec}
    streams = [
        [data for _, data, _ in (await encoded(sock, config, 12, (), kind))[1]]
        for kind in ("prefer-hardware", "no-preference", "prefer-software", "prefer-software")
    ]
    assert streams[0] == streams[1] != streams[2] == streams[3]


@pytest.mark.parametrize("browser", ["macos", "android", "windows"], indirect=True)
async def test_decoded_frames_have_the_format_of_the_devices_decoder(browser):
    """[format, coded size, range, planes, the color of a copy, the drawn color] by who decodes it."""
    platform, sock = browser
    script = """(async () => {
      const [W, H] = SIZE, c = Object.assign(document.createElement('canvas'), {width: W, height: H});
      const g = c.getContext('2d', {willReadFrequently: true}), chunks = []; let config;
      const e = new VideoEncoder({error() {}, output(chunk, m) { chunks.push(chunk); config ||= m.decoderConfig } });
      e.configure({codec: 'avc1.42001f', width: W, height: H, bitrate: 4e6, hardwareAcceleration: 'prefer-software'});
      g.fillStyle = 'rgb(200 60 40)'; g.fillRect(0, 0, W, H);
      const f = new VideoFrame(c, {timestamp: 0}); e.encode(f, {keyFrame: true}); f.close(); await e.flush();
      const out = {};
      for (const hardwareAcceleration of ['prefer-hardware', 'no-preference', 'prefer-software']) {
        const d = new VideoDecoder({error(e) { out[hardwareAcceleration] = String(e) }, output: async f => {
          const data = new Uint8Array(f.allocationSize()), row = [f.format, f.codedWidth, f.codedHeight, f.colorSpace.fullRange];
          g.clearRect(0, 0, W, H); g.drawImage(f, 0, 0);
          out[hardwareAcceleration] = [...row, [...g.getImageData(W / 2, H / 2, 1, 1).data].slice(0, 3)];
          const planes = await f.copyTo(data);
          out[hardwareAcceleration].push(planes.length, [...data.slice(0, 3)]); f.close();
        }});
        d.configure({...config, hardwareAcceleration}); d.decode(chunks[0]); await d.flush();
        await new Promise(r => setTimeout(r, 50));
      }
      return out;
    })()"""
    big = await run(sock, script.replace("SIZE", "[640, 368]"))
    hardware, software = big["prefer-hardware"], big["prefer-software"]
    assert big["no-preference"] == hardware
    assert software[:4] == ["I420", 640, 368, True] and software[5] == 3
    want = {
        "macos": ["NV12", 640, 368, False],
        "windows": ["NV12", 640, 368, True],
        "android": ["RGBA", 640, 368, True],
    }
    assert hardware[:4] == want[platform] and hardware[5] == (1 if platform == "android" else 2)
    for drawn in (hardware[4], software[4], *([hardware[6]] if platform == "android" else [])):
        assert all(abs(a - b) <= 4 for a, b in zip(drawn, (200, 60, 40), strict=True)), drawn
    if platform == "macos":  # 16..235
        assert abs(hardware[6][0] - (16 + software[6][0] * 219 / 255)) <= 1
    # below 360 lines a browser with the choice decodes in software
    small = await run(sock, script.replace("SIZE", "[320, 240]"))
    assert small["prefer-hardware"][0] == want[platform][0] and small["no-preference"] == small["prefer-software"]


RECORD = """(async () => {
  const [W, H] = [640, 480], canvas = document.createElement('canvas'); canvas.width = W; canvas.height = H;
  const g = canvas.getContext('2d'); let n = 0;
  const timer = setInterval(() => { g.fillStyle = `hsl(${n * 7} 90% 50%)`; g.fillRect(0, 0, W, H);
    g.fillStyle = '#fff'; g.fillRect(n++ * 5 % 600, 100, 40, 40); }, 33);
  const recorder = new MediaRecorder(canvas.captureStream(30), {mimeType: 'video/mp4; codecs="avc1.42001f"'}), chunks = [];
  recorder.ondataavailable = e => chunks.push(e.data);
  recorder.start(); await new Promise(r => setTimeout(r, 2500));
  await new Promise(r => { recorder.onstop = r; recorder.stop(); }); clearInterval(timer);
  const blob = new Blob(chunks), v = document.createElement('video'); v.muted = true;
  v.src = URL.createObjectURL(blob); await v.play();
  const f = new VideoFrame(v), format = [f.format, f.codedWidth, f.codedHeight, f.colorSpace.fullRange]; f.close();
  const bytes = new Uint8Array(await blob.arrayBuffer()); let s = '';
  for (let i = 0; i < bytes.length; i += 32768) s += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return [btoa(s), format];
})()"""


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
async def test_a_recording_is_written_by_the_same_encoder(browser, tmp_path):
    platform, sock = browser
    data, frame = await run(sock, RECORD)
    data = base64.b64decode(data)
    record = data[data.index(b"avcC") + 4 :]
    assert record[8] == (0x27 if platform == "macos" else 0x67) and record[2] == 0  # NAL header, no constraint flags
    count, said = await ffmpeg(data, tmp_path, "mp4")
    assert count > 40 and said == ""
    assert frame[:3] == ["NV12" if platform == "macos" else "RGBA", 640, 480]
    assert platform == "android" or frame[3] is False


HEVC = "hvc1.1.6.L93.B0"
hevc_encoder = pytest.mark.skipif("hevc_encoder" not in MANIFEST.get("features", []), reason="needs patch 0196")


def hevc_built():
    return "hevc_encoder" in MANIFEST.get("features", [])


def hevc_units(data):
    """[nal_unit_type, the unit] of a stream with four-byte lengths or with start codes"""
    end = 0  # where the lengths lead: a unit's own may begin as a start code does
    while end + 4 < len(data):
        end += 4 + int.from_bytes(data[end : end + 4])
    if end == len(data):
        parts = list(units(data))
    else:
        parts = [p for p in data.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1") if p]
    return [(p[0] >> 1 & 63, p) for p in parts]


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
@pytest.mark.parametrize("size", [(640, 368), (854, 480), (1280, 720)])
async def test_hevc_is_encoded_where_the_device_encodes_it(browser, size, tmp_path):
    """Main profile and tier at the picture's own level, one slice for each picture, parameter sets in the description
    only, key frames of hardware without leading pictures, and every picture decodes: a Mac encodes it in software too."""
    platform, sock = browser
    width, height = size
    config = {**H264, "codec": HEVC, "width": width, "height": height}
    kinds = ["prefer-hardware", "no-preference"] + (["prefer-software"] if platform == "macos" else [])
    streams = {}
    for kind in kinds:
        description, chunks = await encoded(sock, config, 30, [17], kind)
        assert description[:6].hex() == "010160000000", description.hex()  # Main, compatible with Main 10
        assert description[12] == {640: 63, 854: 90, 1280: 93}[width]
        key = 19 if kind == "prefer-software" else 20
        assert [[t for t, _ in hevc_units(data)] for _, data, _ in chunks] == [
            [key if i in (0, 17) else 1] for i in range(30)
        ]
        assert [k for k, _, _ in chunks] == ["key" if i in (0, 17) else "delta" for i in range(30)]
        streams[kind] = [data for _, data, _ in chunks]
    assert streams["prefer-hardware"] == streams["no-preference"]

    _, annexb = await encoded(sock, {**config, "hevc": {"format": "annexb"}}, 30, [17])
    assert [[t for t, _ in hevc_units(data)] for _, data, _ in annexb[16:19]] == [[1], [32, 33, 34, 20], [1]]
    assert await ffmpeg(b"".join(data for _, data, _ in annexb), tmp_path, "hevc") == (30, "")


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos", "android", "windows"], indirect=True)
async def test_what_hevc_encoding_the_device_has(browser):
    platform, sock = browser
    seen = await run(
        sock,
        """(async () => {
          const out = {}, ask = async (name, more) => {
            out[name] = (await VideoEncoder.isConfigSupported({codec: CODEC, width: 640, height: 368, ...more})).supported };
          for (const hardwareAcceleration of ['prefer-hardware', 'no-preference', 'prefer-software'])
            await ask(hardwareAcceleration, {hardwareAcceleration});
          for (const scalabilityMode of ['L1T2', 'L1T3']) await ask(scalabilityMode, {scalabilityMode});
          await ask('quantizer', {bitrateMode: 'quantizer'});
          await ask('main10', {codec: 'hvc1.2.4.L93.B0'});
          out.record = ['hvc1.1.6.L93.B0', 'hev1.1.6.L93.B0', 'hvc1', 'hvc1.2.4.L93.B0'].map(
            c => MediaRecorder.isTypeSupported(`video/mp4; codecs="${c}"`));
          return out;
        })()""".replace("CODEC", json.dumps(HEVC)),
    )
    assert seen == {
        "prefer-hardware": True,
        "no-preference": True,
        "prefer-software": platform == "macos",
        "L1T2": platform == "macos",  # Apple silicon with macOS 14
        "L1T3": False,
        "quantizer": platform == "macos",
        "main10": False,
        "record": [True, True, False, False],
    }


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos"], indirect=True)
async def test_a_new_bitrate_takes_effect_without_a_key_frame(browser):
    _, sock = browser
    kinds, sizes = await run(
        sock,
        """(async () => {
          const c = Object.assign(document.createElement('canvas'), {width: 640, height: 368}), g = c.getContext('2d');
          const kinds = [], sizes = [], config = {codec: CODEC, width: 640, height: 368, framerate: 30, bitrate: 3e6};
          const e = new VideoEncoder({error(x) { kinds.push(String(x)) }, output(k) { kinds.push(k.type); sizes.push(k.byteLength) }});
          e.configure(config);
          for (let i = 0; i < 90; i++) {
            if (i === 45) e.configure({...config, bitrate: 6e5});
            for (let k = 0; k < 300; k++) { g.fillStyle = `hsl(${k * 31 + i * 7} 70% 50%)`; g.fillRect((k * 53 + i * 3) % 640, k * 29 % 368, 30, 20); }
            const f = new VideoFrame(c, {timestamp: i * 33333}); e.encode(f); f.close(); if (i % 8 === 7) await e.flush(); }
          await e.flush(); return [kinds, sizes];
        })()""".replace("CODEC", json.dumps(HEVC)),
    )
    assert kinds == ["key"] + ["delta"] * 89
    before, after = sum(sizes[15:45]) / 30, sum(sizes[60:]) / 30
    assert before > 3 * after, (before, after)


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
async def test_a_recording_in_hevc_plays(browser, tmp_path):
    _, sock = browser
    data, frame = await run(sock, RECORD.replace("avc1.42001f", HEVC))
    data = base64.b64decode(data)
    record = data[data.index(b"hvcC") + 4 :]
    assert record[:2] == b"\x01\x01" and b"avcC" not in data
    count, said = await ffmpeg(data, tmp_path, "mp4")
    assert count > 40 and said == ""
    assert frame[1:3] == [640, 480]


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos"], indirect=True)
async def test_hevc_has_the_two_layers_of_a_mac(browser, tmp_path):
    """Layer 0 alone is a stream with the same pictures; nothing refers to those of layer 1."""
    _, sock = browser
    config = {**H264, "codec": HEVC, "scalabilityMode": "L1T2", "hevc": {"format": "annexb"}}
    _, chunks = await encoded(sock, config, 30, [17])
    count = [i if i < 17 else i - 17 for i in range(30)]
    assert [layer for _, _, layer in chunks] == [i % 2 for i in count]
    pictures = [[(t, unit[1] & 7) for t, unit in hevc_units(data) if t < 32] for _, data, _ in chunks]
    assert pictures == [[(20, 1) if not i else (2, 2) if i % 2 else (1, 1)] for i in count]
    both, base = [], []
    for sums, data in ((both, chunks), (base, [c for c in chunks if not c[2]])):
        (tmp_path / "layers.hevc").write_bytes(b"".join(c[1] for c in data))
        command = ["ffmpeg", "-v", "warning", "-i", str(tmp_path / "layers.hevc"), "-f", "framemd5", "-"]
        r = subprocess.run(command, capture_output=True, text=True, check=True)
        assert r.stderr == ""
        sums += [line.split(",")[-1].strip() for line in r.stdout.splitlines() if not line.startswith("#")]
    assert len(both) == 30 and base == [s for s, i in zip(both, count, strict=True) if not i % 2]


# Encodes `counts` pictures with each of the configurations in turn, on one encoder
TURNS = """(async () => {
  const c = document.createElement('canvas'), g = c.getContext('2d'), out = [], base = BASE;
  let turn = 0, failed = null, n = 0;
  const e = new VideoEncoder({error(x) { failed = String(x) }, output(k, m) {
    (out[turn] ||= []).push([k.type, k.byteLength, m.svc?.temporalLayerId ?? null, m.decoderConfig?.codedWidth ?? null]) }});
  for (const {count, quantizer, ...more} of TURNS) {
    const config = {...base, ...more}; [c.width, c.height] = [config.width, config.height];
    try { e.configure(config) } catch (x) { failed = String(x) }
    for (let i = 0; i < count && !failed; i++, n++) {
      for (let k = 0; k < 400; k++) { g.fillStyle = `hsl(${k * 31 + n * 7} 70% 50%)`; g.fillRect((k * 53 + n * 3) % c.width, k * 29 % c.height, 30, 20); }
      const f = new VideoFrame(c, {timestamp: n * 33333});
      e.encode(f, quantizer ? {[base.codec.startsWith('avc') ? 'avc' : 'hevc']: {quantizer}} : {}); f.close();
      if (n % 8 === 7) await e.flush().catch(() => 0); }
    await e.flush().catch(() => 0); turn++; }
  return [out, failed];
})()"""


async def turns(sock, base, *configs):
    base = {"width": 640, "height": 368, "framerate": 30, "bitrate": 1_000_000, **base}
    return await run(sock, TURNS.replace("BASE", json.dumps(base)).replace("TURNS", json.dumps(configs)))


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos"], indirect=True)
@pytest.mark.parametrize("mode", ["L1T1", "L1T2"])
async def test_hevc_on_a_mac_takes_a_quantizer_for_each_picture(browser, mode):
    _, sock = browser
    base = {"codec": HEVC, "bitrateMode": "quantizer", "scalabilityMode": mode}
    (fine, coarse, again), failed = await turns(
        sock, base, {"count": 8, "quantizer": 16}, {"count": 8, "quantizer": 45}, {"count": 8, "quantizer": 16}
    )
    assert failed is None and [k for k, *_ in fine + coarse + again] == ["key"] + ["delta"] * 23
    assert min(s for _, s, *_ in fine[1:] + again) > 3 * max(s for _, s, *_ in coarse)


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
@pytest.mark.parametrize("codec", ["avc1.42001f", pytest.param(HEVC, marks=hevc_encoder)])
async def test_what_a_running_hardware_encoder_changes(browser, codec):
    """The layers stay as they began and a new bitrate or frame rate needs no key frame; for a new size and another
    rate control the browser starts another encoder."""
    _, sock = browser
    (first, layers, rate, size, constant), failed = await turns(
        sock,
        {"codec": codec, "hardwareAcceleration": "no-preference"},
        {"count": 6},
        {"count": 6, "scalabilityMode": "L1T3"},
        {"count": 6, "bitrate": 3_000_000, "framerate": 15},
        {"count": 6, "width": 854, "height": 480},
        {"count": 6, "width": 854, "height": 480, "bitrateMode": "constant"},
    )
    assert failed is None
    kinds = [[k for k, *_ in part] for part in (first, layers, rate, size, constant)]
    new, same = ["key"] + ["delta"] * 5, ["delta"] * 6
    assert kinds == [new, same, same, new, new]
    assert size[0][3] == 854


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
async def test_no_answer_is_other_than_what_configure_does(browser):
    """The devices' encoders begin with 16 by 16; an odd size is even in HEVC's stream."""
    _, sock = browser
    seen = await run(
        sock,
        """(async () => {
          const out = [];
          for (const codec of CODECS) for (const [width, height] of [[8, 8], [14, 640], [16, 16], [641, 367], [642, 367]])
            for (const hardwareAcceleration of ['prefer-hardware', 'no-preference']) {
              const config = {codec, width, height, bitrate: 1e6, framerate: 30, hardwareAcceleration}; let failed = false, count = 0;
              const {supported} = await VideoEncoder.isConfigSupported(config);
              const e = new VideoEncoder({error() { failed = true }, output() { count++ }});
              e.configure(config); await e.flush().catch(() => 0);
              if (!failed) { const c = new OffscreenCanvas(width, height); c.getContext('2d').fillRect(0, 0, 9, 9);
                const f = new VideoFrame(c, {timestamp: 0}); e.encode(f); f.close(); await e.flush().catch(() => 0); }
              out.push([codec.slice(0, 4), width, height, supported, !failed && count === 1]); }
          return out;
        })()""".replace("CODECS", json.dumps(["avc1.42001f"] + ([HEVC] if hevc_built() else []))),
    )
    assert [s for s in seen if s[3] != s[4]] == []
    # Chrome itself refuses H.264 in odd sizes.
    odd = [["avc1", 641, 367], ["avc1", 642, 367]]
    assert [s for s in seen if s[3] != (min(s[1:3]) >= 16 and s[:3] not in odd)] == []


@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
async def test_a_small_file_is_decoded_in_software(browser):
    """In a file below 360 lines the browser's own decoder comes first; Media Source has the device's."""
    platform, sock = browser
    seen = await run(
        sock,
        """(async () => {
          const record = async (width, height) => {
            const c = Object.assign(document.createElement('canvas'), {width, height}), g = c.getContext('2d'); let n = 0;
            const timer = setInterval(() => { g.fillStyle = `hsl(${n++ * 7} 90% 50%)`; g.fillRect(0, 0, width, height) }, 33);
            const r = new MediaRecorder(c.captureStream(30), {mimeType: TYPE}), chunks = [];
            r.ondataavailable = e => chunks.push(e.data); r.start(); await new Promise(f => setTimeout(f, 1200));
            await new Promise(f => { r.onstop = f; r.stop() }); clearInterval(timer); return new Blob(chunks) };
          const format = async (blob, source) => {
            const v = document.createElement('video'); v.muted = true;
            if (source) { const m = new MediaSource(); v.src = URL.createObjectURL(m); await new Promise(f => m.onsourceopen = f);
              const b = m.addSourceBuffer(TYPE); b.appendBuffer(await blob.arrayBuffer());
              await new Promise(f => b.onupdateend = f); m.endOfStream(); }
            else v.src = URL.createObjectURL(blob);
            const shown = new Promise(f => v.requestVideoFrameCallback(f)); await v.play(); await shown;
            const f = new VideoFrame(v), out = [f.format, f.colorSpace.fullRange]; f.close(); v.remove(); return out };
          const small = await record(320, 240), big = await record(640, 480);
          return [await format(small), await format(small, true), await format(big)];
        })()""".replace("TYPE", json.dumps('video/mp4; codecs="avc1.42001f"')),
    )
    hardware = ["NV12", False] if platform == "macos" else ["RGBA", True]
    # A Mac has the pictures of its own decoder copied for the compositor.
    assert seen == [["NV12" if platform == "macos" else "I420", True], hardware, hardware]


@hevc_encoder
@pytest.mark.parametrize("browser", ["macos", "android"], indirect=True)
@pytest.mark.parametrize("rate", [15, 30, 60])
async def test_hevc_keeps_to_its_bitrate_at_any_frame_rate(browser, rate):
    platform, sock = browser
    (sizes,), failed = await turns(sock, {"codec": HEVC, "framerate": rate, "bitrate": 1_500_000}, {"count": 72})
    assert failed is None
    got = sum(size for _, size, *_ in sizes[12:]) * 8 * rate / 60
    assert got == pytest.approx(1_500_000 * (0.8 if platform == "macos" else 0.95), rel=0.15)


@pytest.mark.parametrize("browser", ["macos"], indirect=True)
async def test_the_software_encoder_keeps_its_rate_control(browser):
    """It has no quantizers: asked for them while it runs, it goes on with the default bitrate."""
    _, sock = browser
    totals = []
    for later in ({"bitrateMode": "quantizer"}, {"bitrate": 511_111}):
        base = {"codec": "avc1.42001f", "bitrate": 100_000, "hardwareAcceleration": "prefer-software"}
        (_, sizes), failed = await turns(sock, base, {"count": 16}, {"count": 40, **later})
        assert failed is None
        totals.append(sum(size for _, size, *_ in sizes))
    assert totals[0] == pytest.approx(totals[1], rel=0.05)
