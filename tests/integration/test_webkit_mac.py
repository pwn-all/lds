"""The WebKit backend on the Cocoa port (macOS: native/webkit/mac, runner_mac.py): an iPhone's and a Mac's identity from
LDS on the LDS WebKit for macOS, in the page and in a worker, and never this Mac's own screen, zone, languages or fonts.
Skips elsewhere and on a Mac without the prefix (lds.runtime.webkit.status "missing")."""

import json
import sys

import pytest

from lds.runtime import webkit

pytestmark = [pytest.mark.skipif(sys.platform != "darwin", reason="the Cocoa port runs on macOS"),
              pytest.mark.usefixtures("webkit_engine")]  # fmt: skip

IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.5 Mobile/15E148 Safari/604.1")  # fmt: skip
SAFARI = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 "
          "Safari/605.1.15")  # fmt: skip
# a family by name is there when text in it measures otherwise than in the generic fallback
PROBE = """(async function () {
  const c = new OffscreenCanvas(8, 8).getContext('2d');
  const w = (f) => { c.font = '20px ' + f; return c.measureText('mmmmmmiiiiilllWW').width; };
  const realm = () => ({ua: navigator.userAgent, platform: navigator.platform, cores: navigator.hardwareConcurrency,
    lang: navigator.language, langs: navigator.languages, intl: Intl.DateTimeFormat().resolvedOptions().locale,
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone});
  const src = 'const c = new OffscreenCanvas(8, 8).getContext("2d"); postMessage({ua: navigator.userAgent, ' +
    'platform: navigator.platform, cores: navigator.hardwareConcurrency, lang: navigator.language, ' +
    'langs: navigator.languages, intl: Intl.DateTimeFormat().resolvedOptions().locale, ' +
    'tz: Intl.DateTimeFormat().resolvedOptions().timeZone})';
  const worker = await new Promise((r) => { const wk = new Worker(URL.createObjectURL(new Blob([src])));
    wk.onmessage = (e) => r(e.data); });
  return JSON.stringify({page: realm(), worker,
    screen: [screen.width, screen.height, screen.availLeft, screen.availTop, screen.availWidth, screen.availHeight,
             screen.colorDepth],
    window: [innerWidth, innerHeight, outerWidth, outerHeight, screenX, screenY], dpr: devicePixelRatio,
    p3: matchMedia('(color-gamut: p3)').matches, hdr: matchMedia('(dynamic-range: high)').matches,
    fonts: Object.fromEntries(['Georgia', 'Verdana', 'Menlo', 'Geneva'].map((f) => [f, w(f + ', serif') !== w('serif')]))});
})()"""


def probe(env: dict, device: dict) -> dict:
    out = webkit.run(env, "about:blank", action="call_async", script=f"return await {PROBE}", device=device)
    return json.loads(out["result"])


def test_an_iphone_is_its_identity_on_the_cocoa_port():
    env = {"user_agent": IPHONE, "platform": "iPhone", "languages": ["fr-FR", "fr"], "timezone": "Pacific/Auckland",
           "hardware_concurrency": 6, "device_scale_factor": 3, "screen": {"width": 390, "height": 844},
           "fonts": {"families": ["Georgia", "Verdana"]}}  # fmt: skip
    device = {"avail": {"left": 0, "top": 0, "width": 390, "height": 844}, "color_gamut": "p3",
              "dynamic_range": "high",
              "window": {"inner": {"width": 390, "height": 664}, "outer": {"width": 390, "height": 844}}}  # fmt: skip
    got = probe(env, device)
    realm = {"ua": IPHONE, "platform": "iPhone", "cores": 6, "lang": "fr-FR", "langs": ["fr-FR"], "intl": "fr-FR",
             "tz": "Pacific/Auckland"}  # fmt: skip
    assert got["page"] == realm and got["worker"] == realm, got  # Safari lists the primary language only
    assert got["screen"] == [390, 844, 0, 0, 390, 844, 24], got  # mac/0011, never this Mac's (none over SSH)
    assert got["window"] == [390, 664, 390, 844, 0, 0] and got["dpr"] == 3, got
    assert got["p3"] is True and got["hdr"] is True, got
    # mac/0012: the profile's families only; this Mac's Menlo and Geneva are not found by name (Arial is not probed:
    # WebKit draws a missing Arial as Helvetica, one of Safari's generic families)
    assert got["fonts"] == {"Georgia": True, "Verdana": True, "Menlo": False, "Geneva": False}, got


def test_a_mac_has_its_available_area_and_srgb_without_the_profiles_absent_fonts():
    env = {"user_agent": SAFARI, "platform": "MacIntel", "languages": ["de-DE"], "timezone": "Europe/Berlin",
           "hardware_concurrency": 10, "device_scale_factor": 2, "screen": {"width": 1470, "height": 956},
           "fonts": {"families": ["Menlo", "Geneva"]}}  # fmt: skip
    device = {"avail": {"left": 0, "top": 37, "width": 1470, "height": 833},
              "window": {"inner": {"width": 1470, "height": 752}, "outer": {"width": 1470, "height": 833}}}
    got = probe(env, device)
    assert got["page"]["tz"] == "Europe/Berlin" and got["page"]["lang"] == "de-DE" and got["worker"]["cores"] == 10
    assert got["screen"] == [1470, 956, 0, 37, 1470, 833, 24] and got["dpr"] == 2, got
    assert got["p3"] is False and got["hdr"] is False, got  # no LDS_COLOR_GAMUT: sRGB, not this Mac's display
    assert got["fonts"] == {"Georgia": False, "Verdana": False, "Menlo": True, "Geneva": True}, got


# What a page reads of the audio output, the voices and the animation frames (mac 0013-0015)
OUTPUT = """(async function () {
  const c = new AudioContext(); const audio = [c.sampleRate, c.destination.maxChannelCount, c.baseLatency];
  const o = c.createOscillator(); o.connect(c.destination); o.start(); await c.resume();
  await new Promise((r) => setTimeout(r, 300)); const playing = [c.state, c.outputLatency]; c.close();
  const voices = speechSynthesis.getVoices().map((v) => [v.name, v.lang, v.voiceURI, v.localService, v.default]);
  const said = await new Promise((r) => { const u = new SpeechSynthesisUtterance('two words'), seen = [];
    for (const e of ['start', 'boundary', 'end']) u.addEventListener(e, (ev) => { seen.push([e, ev.charIndex]);
      if (e === 'end') r(seen); });
    speechSynthesis.speak(u); setTimeout(() => r(seen), 5000); });
  const t = []; await new Promise((r) => { const f = (ts) => { t.push(ts); t.length < 31 ? requestAnimationFrame(f) : r(); };
    requestAnimationFrame(f); setTimeout(r, 5000); });
  return JSON.stringify({audio, playing, voices, said, frames: t.length, hz: (t.length - 1) * 1000 / (t[t.length - 1] - t[0])});
})()"""


def test_the_audio_output_voices_and_frame_rate_are_the_devices_never_this_macs():
    """mac 0014: AudioContext's rate, baseLatency and maxChannelCount are the profile's output (this Mac: 48 kHz
    stereo); mac 0015: speechSynthesis lists the device's voices and speaks them silently (never AVSpeechSynthesizer's,
    this Mac's); mac 0013: requestAnimationFrame runs at the device's rate, also over SSH, where no display link is."""
    voice = {"name": "Samantha", "lang": "en-US", "local": True, "default": True,
             "uri": "com.apple.voice.compact.en-US.Samantha"}  # fmt: skip
    env = {"user_agent": IPHONE, "platform": "iPhone", "languages": ["en-US"],
           "audio_output": {"sample_rate": 44100, "channels": 1}, "max_fps": 30}  # fmt: skip
    out = webkit.run(env, "about:blank", action="call_async", script=f"return await {OUTPUT}",
                     device={"speech_voices": [voice], "speech_synthesis": True})  # fmt: skip
    got = json.loads(out["result"])
    assert got["audio"] == [44100, 1, 128 / 44100], got
    # playing, WebKit's own fixed outputLatency (Safari's with fingerprinting protection), not this Mac's device's
    assert got["playing"][0] == "running" and abs(got["playing"][1] - 512 / 44100) < 1e-6, got  # a float division
    assert got["voices"] == [["Samantha", "en-US", "com.apple.voice.compact.en-US.Samantha", True, True]], got
    assert [e[0] for e in got["said"]] == ["start", "boundary", "boundary", "end"], got  # silent, as on GTK (0041)
    assert [e[1] for e in got["said"] if e[0] == "boundary"] == [0, 4], got  # each word's first character
    assert got["frames"] == 31 and abs(got["hz"] - 30) < 2, got
    # without voices none, never this Mac's; without a rate requestAnimationFrame still runs (60 Hz over SSH)
    out = webkit.run({"user_agent": IPHONE, "platform": "iPhone"}, "about:blank", action="call_async",
                     script=f"return await {OUTPUT}", device={"speech_synthesis": True})  # fmt: skip
    got = json.loads(out["result"])
    assert got["voices"] == [] and got["frames"] == 31, got


TYPES = """(async function () {
  const v = document.createElement('video'), ask = (t) => v.canPlayType(t);
  const info = async (t) => (await navigator.mediaCapabilities.decodingInfo({type: 'file', video: {contentType: t,
    width: 640, height: 360, bitrate: 1e6, framerate: 30}})).supported;
  return JSON.stringify({play: [ask('video/mp4; codecs="avc1.42E01E"'), ask('video/webm; codecs="vp9"'),
                                ask('audio/ogg; codecs="opus"')],
    mse: [MediaSource.isTypeSupported('video/mp4; codecs="avc1.42E01E"'), MediaSource.isTypeSupported('video/webm; codecs="vp9"')],
    caps: [await info('video/mp4; codecs="avc1.42E01E"'), await info('video/webm; codecs="vp9"')],
    rec: [MediaRecorder.isTypeSupported('video/mp4; codecs="avc1"'), MediaRecorder.isTypeSupported('video/webm')],
    codecs: [(await VideoDecoder.isConfigSupported({codec: 'avc1.42E01E'})).supported,
             (await VideoDecoder.isConfigSupported({codec: 'vp09.00.10.08'})).supported,
             (await AudioDecoder.isConfigSupported({codec: 'opus', sampleRate: 48000, numberOfChannels: 2})).supported,
             (await VideoEncoder.isConfigSupported({codec: 'avc1.42E01E', width: 640, height: 360})).supported,
             (await VideoEncoder.isConfigSupported({codec: 'vp8', width: 640, height: 360})).supported]});
})()"""


def test_the_media_types_are_the_devices_on_the_cocoa_port():
    """mac 0016 (0033's counterpart): canPlayType, MediaSource.isTypeSupported, MediaCapabilities.decodingInfo,
    MediaRecorder.isTypeSupported and WebCodecs answer the device's types only; this Mac plays and encodes VP9, VP8
    and Opus."""
    device = {"media_types": "video/mp4:avc1 audio/mp4:mp4a", "media_encode_types": "video/mp4:avc1 video/mp4:mp4a"}
    out = webkit.run({"user_agent": IPHONE, "platform": "iPhone"}, "about:blank", action="call_async",
                     script=f"return await {TYPES}", device=device)  # fmt: skip
    got = json.loads(out["result"])
    assert got == {"play": ["probably", "", ""], "mse": [True, False], "caps": [True, False], "rec": [True, False],
                   "codecs": [True, False, False, True, False]}, got  # WebCodecs: a listed codec, under any container


MSE = """(async function () {
  const v = document.createElement('video'), hev1 = 'video/mp4; codecs="hev1.1.6.L93.B0"';
  const info = async (type, t) => (await navigator.mediaCapabilities.decodingInfo({type, video: {contentType: t,
    width: 640, height: 360, bitrate: 1e6, framerate: 30}})).supported;
  return JSON.stringify({play: [v.canPlayType(hev1), v.canPlayType('audio/flac')],
    mse: [MediaSource.isTypeSupported(hev1), MediaSource.isTypeSupported('audio/flac'),
          MediaSource.isTypeSupported('video/mp4; codecs="avc1.42E01E"')],
    caps: [await info('file', hev1), await info('media-source', hev1)]});
})()"""


def test_media_source_answers_from_its_own_list_on_the_cocoa_port():
    """mac 0040 (0104's LDS_MEDIA_SOURCE_TYPES on Cocoa): a Mac's Safari answers MediaSource from AVFoundation's parser,
    hev1 yes where canPlayType says "", audio/flac no where canPlayType says "maybe" (the capture's media types
    answers); MediaSource.isTypeSupported and MediaCapabilities for media-source take the list, canPlayType and
    MediaCapabilities for a file LDS_MEDIA_TYPES."""
    if "media_source_types" not in webkit.features():
        pytest.skip("the prefix predates mac 0040")
    device = {"media_types": "video/mp4:avc1 audio/flac", "media_source_types": "video/mp4:avc1 video/mp4:hev1"}
    out = webkit.run({"user_agent": SAFARI, "platform": "MacIntel"}, "about:blank", action="call_async",
                     script=f"return await {MSE}", device=device)  # fmt: skip
    got = json.loads(out["result"])
    assert got == {"play": ["", "maybe"], "mse": [True, False, True], "caps": [False, True]}, got
