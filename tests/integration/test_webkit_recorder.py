"""MediaRecorder as Safari's (MediaRecorderPrivateAVFImpl): the names it takes, the names it then has, and what it
writes."""

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
PLAIN = "video/mp4:avc1 video/mp4:mp4a audio/mp4:mp4a video/webm:vp8 video/webm:vp9"
AV1 = {"media_encode_types": "video/mp4:av01 " + PLAIN}
IPHONE = {"safari_platform": "iphone", "safari272": "ios", "safari27": "ios", "apple_css": "ios"}

TYPES = """return JSON.stringify(%s.map(t => MediaRecorder.isTypeSupported(t)))"""
YES = ["", "video/mp4", "audio/mp4", "video/webm", "audio/webm", "VIDEO/MP4", 'video/mp4; codecs="hvc1.1.6.L93.B0"',
       'video/mp4; codecs="hev1.1.6.L93.B0"', 'video/mp4; codecs="hvc1."', "video/mp4; codecs=AVC1", "video/mp4; codecs=avc1x",
       "video/mp4; codecs=opus", "video/mp4; codecs=pcm", "audio/mp4; codecs=alac", "video/mp4; codecs=mp4a.40.5",
       "video/webm; codecs=vp9", "video/webm; codecs=vp09.02.10.10", "video/webm; codecs=vp8,opus",
       "audio/webm; codecs=vp08"]  # fmt: skip
NO = ["video/mp4; codecs=hvc1", "video/mp4; codecs=hev1", "video/mp4; codecs=HVC1.1", "video/mp4; codecs=Opus",
      "video/mp4; codecs=vp09.00.10.08", "video/mp4; codecs=flac", "video/mp4; codecs=av1", "video/webm; codecs=avc1",
      "video/webm; codecs=pcm", "video/webm; codecs=vorbis", "video/webm; codecs=VP8", "video/webm; codecs=av01.0.04M.08",
      "video/x-matroska", "video/quicktime", "audio/ogg", "audio/aac", "audio/wav", "video"]  # fmt: skip


def test_the_types_are_matched_as_safari_matches_them(url):  # noqa: F811
    """Only the start of a name is looked at, and only avc1 and mp4a in any case."""
    needs("safari_recorder", "0061")
    device = {**IPHONE, "media_encode_types": PLAIN}
    assert page(url, TYPES % YES, device=device) == [True] * len(YES)
    assert page(url, TYPES % NO, device=device) == [False] * len(NO)


@pytest.mark.parametrize(("types", "expected"), [(AV1, True), ({"media_encode_types": PLAIN}, False)])
def test_av1_is_the_devices_own_answer(url, types, expected):  # noqa: F811
    """Safari records AV1, a browser of another maker on the same iPhone does not."""
    needs("safari_recorder", "0061")
    assert page(url, TYPES % ["video/mp4; codecs=av01.0.04M.08"], device={**IPHONE, **types}) == [expected]


# a moving picture and a tone, each kind alone or both; the file's first box, its sample entries and whether it plays
RECORD = """
  const canvas = document.createElement('canvas'); canvas.width = 320; canvas.height = 240;
  const g = canvas.getContext('2d'), audio = new AudioContext(), tone = audio.createOscillator();
  const out = audio.createMediaStreamDestination(); tone.connect(out); tone.start(); audio.resume();
  let n = 0; const timer = setInterval(() => { g.fillStyle = `hsl(${n * 7} 90%% 50%%)`; g.fillRect(0, 0, 320, 240);
    g.fillStyle = '#fff'; g.fillRect(n++ * 5 %% 300, 100, 20, 20); }, 33);
  const video = canvas.captureStream(30), kinds = %s;
  const stream = new MediaStream([...(kinds.includes('v') ? video.getTracks() : []), ...(kinds.includes('a') ? out.stream.getTracks() : [])]);
  const recorder = new MediaRecorder(stream, {mimeType: %s}), chunks = [], before = recorder.mimeType;
  recorder.ondataavailable = e => chunks.push(e.data);
  const failed = new Promise(r => recorder.onerror = e => r('error ' + e.error));
  try { recorder.start(); } catch (e) { clearInterval(timer); return JSON.stringify([before, e.name]); }
  await new Promise(r => setTimeout(r, 1500));
  const during = recorder.mimeType, stopped = new Promise(r => recorder.onstop = () => r('stopped'));
  recorder.stop(); const end = await Promise.race([failed, stopped]); clearInterval(timer);
  const blob = new Blob(chunks), bytes = new Uint8Array(await blob.arrayBuffer());
  const text = Array.from(bytes, b => b > 31 && b < 127 ? String.fromCharCode(b) : '.').join('');
  const entries = (chunks[0].type.includes('webm') ? ['V_VP8', 'V_VP9', 'A_OPUS', 'A_VORBIS'] : ['avc1', 'hvc1', 'hev1', 'av01', 'mp4a', 'Opus', 'alac'])
    .filter(x => text.includes(x));
  const player = document.createElement('video'); player.muted = true; player.src = URL.createObjectURL(blob);
  const plays = await new Promise(r => { player.onloadeddata = () => r([player.videoWidth, player.videoHeight]);
    player.onerror = () => r(player.error.message); setTimeout(() => r('no data'), 15000); });
  return JSON.stringify([before, during, chunks[0].type, end, entries, plays]);
"""
RECORDED = [
    ("", "va", "video/mp4; codecs=avc1.42000a,mp4a.40.2", ["avc1", "mp4a"]),
    ("", "a", "audio/mp4; codecs=mp4a.40.2", ["mp4a"]),
    ("video/mp4", "a", "video/mp4; codecs=mp4a.40.2", ["mp4a"]),
    ("video/mp4", "v", "video/mp4; codecs=avc1.42000a", ["avc1"]),
    ('video/mp4; codecs="hvc1.1.6.L93.B0"', "v", "video/mp4; codecs=hev1.1.6.L93.B0", ["hvc1"]),
    ('video/mp4; codecs="mp4a.40.2,hev1.1.6.L93.B0"', "va", "video/mp4; codecs=hev1.1.6.L93.B0,mp4a.40.2", ["hvc1", "mp4a"]),
    ("video/mp4; codecs=av01.0.04M.08", "v", "video/mp4; codecs=av01.0.01M.08", ["av01"]),
    ("video/mp4; codecs=opus", "va", "video/mp4; codecs=avc1.42000a,opus", ["avc1", "Opus"]),
    ("audio/mp4; codecs=alac", "a", "audio/mp4; codecs=alac", ["alac"]),
    ("audio/mp4; codecs=mp4a.40.23", "a", "audio/mp4; codecs=mp4a.40.2", ["mp4a"]),
    ("audio/mp4; codecs=mp4a.40.29", "a", "audio/mp4; codecs=mp4a.40.2", ["mp4a"]),
    ("video/webm", "va", "video/webm; codecs=vp8,opus", ["V_VP8", "A_OPUS"]),
    ("video/webm; codecs=vp9", "va", "video/webm; codecs=vp09.00.10.08,opus", ["V_VP9", "A_OPUS"]),
    ("audio/webm", "a", "audio/webm; codecs=opus", ["A_OPUS"]),
]


@pytest.mark.parametrize(("asked", "kinds", "named", "entries"), RECORDED)
def test_a_recording_has_safaris_names_and_plays(url, asked, kinds, named, entries):  # noqa: F811
    needs("safari_recorder", "0061")
    got = page(url, RECORD % (repr(kinds), repr(asked)), device={**IPHONE, **AV1})
    size = [320, 240] if "v" in kinds else [0, 0]
    assert got == [asked, named, named, "stopped", entries, size]


def test_pcm_in_mp4_is_recorded(url):  # noqa: F811
    needs("safari_recorder", "0061")
    got = page(url, RECORD % ("'a'", "'audio/mp4; codecs=pcm'"), device={**IPHONE, **AV1})
    assert got[1:4] == ["audio/mp4; codecs=pcm"] * 2 + ["stopped"] and got[5] == [0, 0]


def test_a_codec_safari_names_but_cannot_select_does_not_start(url):  # noqa: F811
    """isTypeSupported takes any "av01.", the encoder only its Main profile."""
    needs("safari_recorder", "0061")
    got = page(url, RECORD % ("'v'", "'video/mp4; codecs=av01.1.04M.08'"), device={**IPHONE, **AV1})
    assert got == ["video/mp4; codecs=av01.1.04M.08", "NotSupportedError"]
