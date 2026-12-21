"""Patches 0050-0053 in the LDS Chromium build (written, not built yet: these tests skip until a build's
lds-build.json lists their features), through real profiles or the build with its switches, no DevTools Emulation
command or script:

- SC7 (0050, video_devices): a profile lists and opens only its own v4l2loopback camera, none without one, while
  another profile's camera runs on the same host;
- SC8 (0051, codecs_deny_decode): a codec the device lacks does not decode either: WebCodecs, decodeAudioData() and
  <video> fail, an allowed codec of the same kind works;
- SC13 (0052, wheel_mac): a Mac profile's wheel notch through the X display is macOS's tenth of a line
  (4.000244140625 px, wheelDelta 120), whole multiples of it when the notches come fast;
- SC11 (0053, font_fallback): Android's fallback for serif Thai text is fonts.xml's serif font for Thai
  (fallbackFor="serif"), where fontconfig's rules without the switch take the sans one;
- 0102 (font_fallback_win): a Windows identity's fallback for U+2581 is Chrome on Windows' choice (its pan-Unicode
  list's MS PGothic), where fontconfig's sort took Cambria;
- 0104 (font_family_suffix_win): "Franklin Gothic Heavy" and "Arial Narrow" are found as Chrome on Windows finds them;
- 0105 (hint_reliant_linear): a hint-reliant font (PMingLiU-ExtB) keeps its linear advances with a Windows identity;
- 0106 (design_advances_win): a Windows identity measures a font whose em is not a power of two (Ink Free, 1000 units;
  a Sitka instance, 2250, with its HVAR deltas) as DirectWrite does;
- 0107 (gdi_advances_win): a Windows identity measures a font with bitmap strikes (MS Gothic's, Gulim's, Cambria's,
  SimSun-ExtB's files) in GDI's whole pixels where Chrome on Windows does, with DirectWrite's bold simulation.

Needs a build installed by native/chromium/build.sh (LDS_NATIVE_CHROME selects it), ffmpeg with libvpx and FLAC, an
lds-helper on LDS_HELPER_SOCKET with v4l2loopback (cameras), xdotool (wheel) and this host's NotoSansThai and
NotoSerifThai (fonts-noto-core); runs as a regular user."""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import control
from lds.services.consistency import PATCHED
from tests.integration.test_native_device_surfaces import HELPER, MANIFEST, NATIVE, identity, run, start
from tests.integration.test_native_screen_window import x_display
from tests.integration.test_native_switches import evaluate

FEATURES = set(MANIFEST.get("features", []))
# fonts-dejavu-core's and fonts-liberation's files; elsewhere (Windows, macOS) these name copies of them
DEJAVU = Path(os.environ.get("LDS_DEJAVU_DIR") or "/usr/share/fonts/truetype/dejavu")
LIBERATION = Path(os.environ.get("LDS_LIBERATION_DIR") or "/usr/share/fonts/truetype/liberation")
pytestmark = pytest.mark.chromium


def needs(feature: str) -> None:
    if feature not in FEATURES:
        pytest.skip(f"no LDS Chromium build with {feature} (patches 0050-0053 are not built yet)")


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    settings.helper_socket = HELPER  # v4l2loopback cameras
    return settings


UNMADE: dict[str, str] = {}  # the media files this host's ffmpeg could not make, and why


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    """A server of 127.0.0.1 (a secure context) with a page, one VP8 and one VP9 key frame (IVF), a VP8 WebM clip and
    a FLAC and a WAV tone, made by ffmpeg."""
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    d = tmp_path_factory.mktemp("media")
    (d / "index.html").write_text("<!doctype html><title>lds</title><p>media")
    (d / "wheel.html").write_bytes(WHEEL)  # navigate opens http(s) only
    clip = ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=10"]
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:duration=0.5"]
    for args, out in (([*clip, "-frames:v", "1", "-c:v", "libvpx"], "vp8.ivf"),
                      ([*clip, "-frames:v", "1", "-c:v", "libvpx-vp9"], "vp9.ivf"),
                      ([*clip, "-t", "1", "-c:v", "libvpx"], "clip.webm"), (tone, "tone.flac"), (tone, "tone.wav")):  # fmt: skip
        r = subprocess.run(["ffmpeg", "-loglevel", "error", *args, str(d / out)], capture_output=True, timeout=60)
        if r.returncode:  # an ffmpeg without libvpx (the Mac's): only the codec test needs these, it skips
            UNMADE[out] = r.stderr.decode()[-200:]
    handler = partial(SimpleHTTPRequestHandler, directory=str(d))
    handler.log_message = lambda *a: None  # type: ignore[attr-defined]
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


CAMERAS = """(async () => {
  let gum; try { const s = await navigator.mediaDevices.getUserMedia({ video: true })
    gum = s.getVideoTracks()[0].label; s.getTracks().forEach((t) => t.stop()) } catch (e) { gum = e.name }
  const labels = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput').map((d) => d.label)
  return { gum, labels }
})()"""


@pytest.mark.skipif(not HELPER.exists() or shutil.which("ffmpeg") is None, reason="no LDS_HELPER_SOCKET or ffmpeg")
async def test_a_profile_sees_only_its_own_camera(api, container, media):
    needs("video_devices")
    cams = []
    try:
        for label in ("LDS Own Cam", "LDS Other Cam"):  # the other: another profile's camera on this host
            cam = (await api.post("/cameras", json={"name": label, "os_label": label, "backend": "v4l2loopback",
                                                    "source": {"kind": "test_pattern"},
                                                    "settings": {"width": 640, "height": 480, "fps": 15}})).json()  # fmt: skip
            cams.append(cam)
            assert (await api.post(f"/cameras/{cam['id']}/start")).json()["status"] == "running"
        for camera, want in ((cams[0]["id"], ["LDS Own Cam"]), (None, [])):
            p, sock = await start(api, container, identity("windows"), camera_id=camera,
                                  permissions={"camera": "granted"})  # fmt: skip
            try:
                assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{media}/"}))["ok"]
                seen = await run(sock, CAMERAS)
                assert seen == {"gum": want[0] if want else "NotFoundError", "labels": want}, seen
                report = (await api.post(f"/profiles/{p['id']}/validate")).json()
                got = report["params"]["video_devices"], report["accuracy"]["video_devices"]
                assert got == (PATCHED, "bit_exact"), report
            finally:
                await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
    finally:
        for cam in cams:
            await api.post(f"/cameras/{cam['id']}/stop")


DECODE = """(async () => {
  const frame = async (url) => { const b = new Uint8Array(await (await fetch(url)).arrayBuffer())
    return b.slice(44, 44 + new DataView(b.buffer).getUint32(32, true)) }  // IVF: 32-byte header, 12 a frame
  const decode = (codec, data) => new Promise((res) => { try {
    const d = new VideoDecoder({ output: (f) => { f.close(); res('frame') }, error: (e) => res(e.name) })
    d.configure({ codec }); d.decode(new EncodedVideoChunk({ type: 'key', timestamp: 0, data }))
    d.flush().catch((e) => res(e.name)); setTimeout(() => res('timeout:' + d.state), 5000) } catch (e) { res(e.name) } })
  const audio = async (url) => { try {
    return (await new OfflineAudioContext(1, 1, 48000).decodeAudioData(await (await fetch(url)).arrayBuffer())).length > 0
  } catch (e) { return e.name } }
  const video = await new Promise((res) => { const v = document.createElement('video'); v.muted = true
    v.onerror = () => res('error ' + v.error.code); v.onplaying = () => res('playing')
    v.src = '/clip.webm'; v.play().catch(() => {}); setTimeout(() => res('timeout'), 5000) })
  return { vp8: await decode('vp8', await frame('/vp8.ivf')), vp9: await decode('vp09.00.10.08', await frame('/vp9.ivf')),
           flac: await audio('/tone.flac'), wav: await audio('/tone.wav'), video }
})()"""


CAMERA = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const [t] = s.getVideoTracks(), v = document.createElement('video');
  v.muted = true; v.srcObject = s; await v.play();
  await new Promise((r) => setTimeout(r, 1000));
  const c = document.createElement('canvas'); c.width = 64; c.height = 48;
  const g = c.getContext('2d'); g.drawImage(v, 0, 0, 64, 48);
  const px = Array.from(g.getImageData(32, 24, 1, 1).data.slice(0, 3));
  const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput').map((d) => d.label);
  const mics = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'audioinput').length;
  const out = {label: t.label, facing: t.getSettings().facingMode || '', px, cams, mics}; t.stop();
  return out;
})()"""


async def test_a_file_camera_has_the_devices_name_and_picture(media, tmp_path):
    """0065 (portable, no driver, no root): the profile's camera is a file the engine plays, under
    the device's label as Chrome writes it ("name (model)"), its facing, the only camera; the microphones stay."""
    needs("file_cameras")
    from lds.media.cameras.manager import file_cameras_switch

    red = tmp_path / "red.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:size=640x480", "-frames:v", "1",
                    "-f", "mjpeg", str(red)], check=True)  # fmt: skip
    label = "Камера MacBook\u00a0Air (0000:0001)"
    seen = await evaluate(media, CAMERA, file_cameras_switch(str(red), label, "user"), "--use-fake-ui-for-media-stream")
    assert (seen["label"], seen["facing"], seen["cams"]) == (label, "user", [label]), seen
    assert seen["px"][0] > 200 and max(seen["px"][1:]) < 60, seen  # the file's red
    none = await evaluate(media, "navigator.mediaDevices.enumerateDevices().then((l) => l.map((d) => d.kind))",
                          "--lds-file-cameras=")  # fmt: skip
    assert "videoinput" not in none, none  # a profile without a camera: none of this machine's


LIVE_CAMERA = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const [t] = s.getVideoTracks(), v = document.createElement('video');
  v.muted = true; v.srcObject = s; await v.play();
  const c = document.createElement('canvas'); c.width = 64; c.height = 48; const g = c.getContext('2d');
  const seen = [];
  for (let i = 0; i < 16; i++) {
    await new Promise((r) => setTimeout(r, 200)); g.drawImage(v, 0, 0, 64, 48);
    const [r, , b] = g.getImageData(32, 24, 1, 1).data;
    seen.push(r > 200 && b < 80 ? 'red' : b > 200 && r < 80 ? 'blue' : 'other');
  }
  const out = {label: t.label, size: [v.videoWidth, v.videoHeight], seen}; t.stop(); return out;
})()"""


@contextlib.contextmanager
def changing_ring(tmp_path: Path, width: int = 640, height: int = 480):
    """A live camera's ring (lds.media.cameras.ring) that a thread fills at 25 fps, red and blue by turns every 0.4 s,
    as LDS's feeder writes a stream: a page sees both colours only if the engine plays it live."""
    from lds.media.cameras.ring import VideoRing

    def jpeg(colour: str) -> bytes:
        return subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c={colour}:size={width}x"
                               f"{height}", "-frames:v", "1", "-f", "mjpeg", "-"], capture_output=True, check=True).stdout  # fmt: skip

    red, blue, black = jpeg("red"), jpeg("blue"), jpeg("black")
    ring = VideoRing(tmp_path / "cam.ring", width, height, 25, black)
    stop = threading.Event()

    def feed() -> None:
        start = time.monotonic()
        while not stop.is_set():
            ring.write(red if int((time.monotonic() - start) / 0.4) % 2 == 0 else blue)
            time.sleep(0.04)

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        yield tmp_path / "cam.ring"
    finally:
        stop.set()
        writer.join()
        ring.close()


async def test_a_live_camera_plays_what_arrives(media, tmp_path):
    """0069 (one's own stream as the camera, on every OS): a file camera whose file is LDS's ring
    plays the newest frame at each tick (red and blue by turns here), at the ring's size, under the device's label."""
    needs("camera_live")
    from lds.media.cameras.manager import file_cameras_switch

    label = "FaceTime HD Camera"
    with changing_ring(tmp_path) as ring:
        seen = await evaluate(media, LIVE_CAMERA, file_cameras_switch(str(ring), label, "user"),
                              "--use-fake-ui-for-media-stream")  # fmt: skip
    assert seen["label"] == label and seen["size"] == [640, 480], seen
    assert "red" in seen["seen"] and "blue" in seen["seen"], seen  # live, not one frame


MODES = """(async () => {
  const v = document.createElement('video'); v.muted = true; document.body.append(v);
  const frame = () => new Promise((r) => { v.requestVideoFrameCallback((now, m) => r([m.width, m.height]));
                                           setTimeout(() => r(null), 3000); });
  const s = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 1280}, height: {ideal: 720}}});
  const [t] = s.getVideoTracks(); v.srcObject = s; await v.play();
  const pick = (o) => [o.width, o.height, o.frameRate, o.resizeMode];
  const caps = t.getCapabilities(), out = {first: pick(t.getSettings()), firstFrame: await frame(),
    caps: [caps.width.max, caps.height.max, caps.frameRate.max]};
  await t.applyConstraints({width: {ideal: 640}, height: {ideal: 480}, frameRate: {ideal: 60}});
  await new Promise((r) => setTimeout(r, 800)); out.vga = pick(t.getSettings()); out.vgaFrame = await frame();
  await t.applyConstraints({width: {exact: 1920}, height: {exact: 1080}});
  await new Promise((r) => setTimeout(r, 800)); out.hd = pick(t.getSettings()); out.hdFrame = await frame();
  const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput');
  out.cams = cams.map((d) => d.label); out.ids = new Set(cams.map((d) => d.deviceId)).size;
  t.stop(); return out;
})()"""


async def test_a_file_camera_has_the_devices_modes(media, tmp_path):
    """0067 (the extended camera test): a file camera offers the device's modes, as a MacBook Air's
    camera in Chrome (capabilities up to its largest, 640x480 a mode of its own, not a scaled one), its frames of the
    started mode's size; the device's other cameras play the same file under their own ids."""
    needs("camera_formats")
    from lds.media.cameras.manager import file_cameras_switch

    feed = tmp_path / "feed.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "2",
                    "-f", "mjpeg", str(feed)], check=True)  # fmt: skip
    modes = [[1280, 720, 30], [640, 480, 30], [1920, 1080, 30], [1760, 1328, 30], [1080, 1920, 30]]
    switch = file_cameras_switch(str(feed), "Камера MacBook\u00a0Air (0000:0001)", None,
                                 [("Камера Обзора стола MacBook\u00a0Air", None, [[640, 480, 30]])], modes)  # fmt: skip
    seen = await evaluate(media, MODES, switch, "--use-fake-ui-for-media-stream")
    assert seen["first"] == [1280, 720, 30, "none"] and seen["firstFrame"] == [1280, 720], seen
    assert seen["caps"] == [1920, 1920, 30], seen
    assert seen["vga"] == [640, 480, 30, "none"] and seen["vgaFrame"] == [640, 480], seen
    assert seen["hd"] == [1920, 1080, 30, "none"] and seen["hdFrame"] == [1920, 1080], seen
    assert len(seen["cams"]) == 2 and seen["ids"] == 2, seen


MICROPHONE = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({audio: true});
  const [t] = s.getAudioTracks(), ctx = new AudioContext();
  await Promise.race([ctx.resume(), new Promise((r) => setTimeout(r, 2000))]);
  const an = ctx.createAnalyser(); an.fftSize = 8192; ctx.createMediaStreamSource(s).connect(an);
  await new Promise((r) => setTimeout(r, 1500));
  const f = new Float32Array(an.frequencyBinCount); an.getFloatFrequencyData(f);
  let k = 0; for (let i = 1; i < f.length; i++) if (f[i] > f[k]) k = i;
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind.startsWith('audio'))
    .map((d) => [d.kind, d.label]);
  const out = {label: t.label, rate: t.getSettings().sampleRate, peak: Math.round(k * ctx.sampleRate / an.fftSize),
               devs}; s.getTracks().forEach((x) => x.stop());
  return out;
})()"""


async def test_a_file_microphone_has_the_devices_names_and_sound(media, tmp_path):
    """0066 (portable, no PulseAudio, no driver): the profile's microphone plays its WAV at the
    profile's rate, and the audio devices are the profile's only, the default named as Chrome on a Mac names it
    ("Default - <name>") or as on Android ("Default")."""
    needs("audio_devices")
    from lds.media.audio import audio_devices_switch

    tone = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t",
                    "1", "-af", "volume=4", str(tone)], check=True)  # fmt: skip
    mic, spk = "Микрофон MacBook Air (Built-in)", "Динамики MacBook Air (Built-in)"
    ui = ("--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--lang=en-US")
    for named, default in ((True, "Default - {}"), (False, "Default")):
        switch = audio_devices_switch([(mic, str(tone))], [spk], 48000, 1, default_named=named)
        seen = await evaluate(media, MICROPHONE, switch, *ui)
        assert seen["devs"] == [["audioinput", default.format(mic)], ["audioinput", mic],
                                ["audiooutput", default.format(spk)], ["audiooutput", spk]], seen  # fmt: skip
        assert seen["label"] == default.format(mic) and seen["rate"] == 48000, seen
        assert 430 <= seen["peak"] <= 450, seen  # the file's 440 Hz, resampled from 44.1 kHz
    # Chrome on Android: its microphones by name, the default output alone (no outputs), each input the same file
    switch = audio_devices_switch([("Speakerphone", str(tone)), ("Headset earpiece", str(tone))], [], 48000, 1,
                                  default_named=False)  # fmt: skip
    seen = await evaluate(media, MICROPHONE, switch, *ui)
    assert seen["devs"] == [["audioinput", "Default"], ["audioinput", "Speakerphone"],
                            ["audioinput", "Headset earpiece"], ["audiooutput", "Default"]], seen  # fmt: skip
    assert seen["label"] == "Default" and 430 <= seen["peak"] <= 450, seen


LIVE = MICROPHONE.replace(
    "devs};",
    """devs, ctxRate: ctx.sampleRate, maxChannels: ctx.destination.maxChannelCount,
               base: ctx.baseLatency, rms: (() => { const d = new Float32Array(4096); an.getFloatTimeDomainData(d);
               return Math.sqrt(d.reduce((a, x) => a + x * x, 0) / d.length); })()};""",
)


async def test_a_live_microphone_and_the_output_format_need_no_pulseaudio(media, tmp_path):
    """0068 (sound without PulseAudio, on every OS): a microphone plays what LDS writes into its ring
    as it arrives (here VirtualAudio's own feeder and ffmpeg, as for a stream), never old sound once the writer stops;
    the profile's output format is what pages get (AudioContext's rate, channels, baseLatency), its output silent."""
    needs("audio_live")
    from lds.media.audio import AudioRing, VirtualAudio, audio_devices_switch

    assert "PULSE_SERVER" not in os.environ
    ring = tmp_path / "a" / "mic.ring"
    audio = VirtualAudio(tmp_path / "a", {"microphone_source": {"kind": "tone", "frequency": 440}, "sample_rate": 48000,
                                          "channels": 1, "ring": str(ring)})  # fmt: skip
    await audio.start()
    ui = ("--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--lang=en-US",
          "--audio-buffer-size=256")  # fmt: skip
    try:
        switch = audio_devices_switch([("Microphone Array", "")], ["Speakers"], 48000, 1, default_named=True,
                                      live=str(ring), output={"sample_rate": 44100, "channels": 2})  # fmt: skip
        seen = await evaluate(media, LIVE, switch, *ui)
    finally:
        await audio.stop()
    assert seen["devs"] == [["audioinput", "Default - Microphone Array"], ["audioinput", "Microphone Array"],
                            ["audiooutput", "Default - Speakers"], ["audiooutput", "Speakers"]], seen  # fmt: skip
    assert seen["label"] == "Default - Microphone Array" and seen["rate"] == 48000, seen
    # the tone, live; its level as the WAV microphone's (0.023): getUserMedia's processing, on by default
    assert 430 <= seen["peak"] <= 450 and seen["rms"] > 0.01, seen
    assert (seen["ctxRate"], seen["maxChannels"], seen["base"]) == (44100, 2, 256 / 44100), seen
    # a writer that stopped: a second of the tone written, then nothing: silence, not its old sound
    stale = AudioRing(tmp_path / "stale.ring", 48000, 1)
    stale.write(bytes(subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:"
                                      "sample_rate=48000", "-t", "1", "-f", "s16le", "-"],
                                     capture_output=True, check=True).stdout))  # fmt: skip
    switch = audio_devices_switch([("Microphone Array", "")], [], 48000, 1, default_named=True,
                                  live=str(tmp_path / "stale.ring"))  # fmt: skip
    quiet = await evaluate(media, LIVE, switch, *ui)
    stale.close()
    assert quiet["rms"] < 1e-4, quiet


LISTED = """(async () => (await navigator.mediaDevices.enumerateDevices()).map((d) => [d.kind, d.label]))()"""


async def test_a_profile_without_devices_lists_none_of_this_machines(media, tmp_path):
    """media_devices-1: what the launch passes a profile without a camera or microphone of its own (manager
    _build_spec): 0065's empty camera list and 0066's lists without inputs list no camera and no microphone of this
    machine, only the profile's speakers, on every OS; the device class's (the Windows template) is its black camera,
    its silent microphone and its speakers."""
    needs("file_cameras")
    needs("audio_devices")
    from lds.media.audio import audio_devices_switch, silent_wav
    from lds.media.cameras.manager import CLASS_CAMERA, file_cameras_switch

    ui = ("--use-fake-ui-for-media-stream", "--lang=en-US")
    none = await evaluate(media, LISTED, "--lds-file-cameras=",
                          audio_devices_switch([], ["Speakers"], 48000, 1, default_named=True), *ui)  # fmt: skip
    assert [k for k, _ in none] == ["audiooutput"] or [k for k, _ in none] == ["audiooutput", "audiooutput"], none
    wav = str(silent_wav(tmp_path / "class.wav"))
    klass = await evaluate(media, LISTED + ".then(async (l) => { await navigator.mediaDevices.getUserMedia("
                           "{audio: true, video: true}).then((s) => s.getTracks().forEach((t) => t.stop())); return "
                           "(await navigator.mediaDevices.enumerateDevices()).map((d) => [d.kind, d.label]); })",
                           file_cameras_switch(str(CLASS_CAMERA), "Integrated Camera (5986:2137)", "user"),
                           audio_devices_switch([("Microphone Array (Realtek(R) Audio)", wav)],
                                                ["Speakers (Realtek(R) Audio)"], 48000, 1, default_named=True),
                           *ui)  # fmt: skip
    assert ["videoinput", "Integrated Camera (5986:2137)"] in klass, klass
    assert ["audioinput", "Microphone Array (Realtek(R) Audio)"] in klass, klass
    assert ["audiooutput", "Speakers (Realtek(R) Audio)"] in klass, klass


GROUPS = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({audio: true});
  const [t] = s.getAudioTracks(), caps = t.getCapabilities();
  const ctx = new AudioContext(); await Promise.race([ctx.resume(), new Promise((r) => setTimeout(r, 2000))]);
  const o = ctx.createOscillator(); o.connect(ctx.destination); o.start(); await new Promise((r) => setTimeout(r, 800));
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind.startsWith('audio'));
  const groups = []; for (const d of devs) if (!groups.includes(d.groupId)) groups.push(d.groupId);
  const out = {devs: devs.map((d) => [d.kind, d.label, groups.indexOf(d.groupId)]), latency: caps.latency,
               output: ctx.outputLatency, state: ctx.state};
  s.getTracks().forEach((x) => x.stop()); await ctx.close();
  return out;
})()"""


async def test_a_windows_laptops_devices_share_their_group_and_the_output_reports_the_devices_latency(media, tmp_path):
    """0085: Chrome on Windows's list: Default, Communications, the device, for the
    microphone and the speakers; Realtek's microphone and speakers in one groupId class, another device its own; the
    microphone's latency range the device's (a MacBook Air's 128..4096 frames); a running AudioContext's outputLatency
    the device's 0.04 within Chrome's 8 ms steps, not the three buffers stock reports."""
    needs("audio_device_groups")  # audio_output_latency comes with it (patch 0085)
    from lds.media.audio import audio_devices_switch, silent_wav

    wav = str(silent_wav(tmp_path / "mic.wav"))
    mic, spk = "Microphone Array (Realtek(R) Audio)", "Speakers (Realtek(R) Audio)"
    switch = audio_devices_switch([(mic, wav), ("USB Headset", wav)], [spk], 48000, 1, default_named=True,
                                  output={"sample_rate": 48000, "channels": 2, "output_latency": 0.04},
                                  groups={mic: 0, spk: 0}, communications=True,
                                  input_latency=(128 / 48000, 4096 / 48000))  # fmt: skip
    ui = ("--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--lang=en-US",
          "--audio-buffer-size=480")  # fmt: skip
    seen = await evaluate(media, GROUPS, switch, *ui)
    realtek = {g for k, label, g in seen["devs"] if "Realtek" in label}
    assert [d[:2] for d in seen["devs"]] == [
        ["audioinput", f"Default - {mic}"], ["audioinput", f"Communications - {mic}"], ["audioinput", mic],
        ["audioinput", "USB Headset"], ["audiooutput", f"Default - {spk}"], ["audiooutput", f"Communications - {spk}"],
        ["audiooutput", spk]], seen  # fmt: skip
    assert len(realtek) == 1 and seen["devs"][3][2] not in realtek, seen  # the headset its own group
    assert abs(seen["latency"]["min"] - 128 / 48000) < 1e-4 and abs(seen["latency"]["max"] - 4096 / 48000) < 1e-4
    assert seen["state"] == "running" and abs(seen["output"] - 0.04) <= 0.0081, seen  # one 8 ms step at most
    plain = audio_devices_switch([(mic, wav)], [spk], 48000, 1, default_named=True,
                                 output={"sample_rate": 48000, "channels": 2})  # fmt: skip
    stock = await evaluate(media, GROUPS, plain, *ui)
    assert len({g for _k, _l, g in stock["devs"]}) == 2 and abs(stock["output"] - 0.04) > 0.0081, stock  # as before


async def test_an_android_phones_microphone_latency_keeps_chrome_on_androids_20_ms_floor(media, tmp_path):
    """section7-media-mic-constraints: a Pixel 9a's or A37's microphone reads latency 0.02..0.04 s; Blink widens the
    device's range to its fallback latency, 20 ms on Android and 10 ms elsewhere, so an Android profile
    (--lds-api-platform=android) keeps 0.02 (patch 0085) where the desktop build gave 0.01."""
    needs("audio_device_groups")
    needs("api_platform")
    from lds.media.audio import audio_devices_switch, silent_wav

    wav = str(silent_wav(tmp_path / "mic.wav"))
    phone = audio_devices_switch([("Default", wav)], [], 48000, 1, default_named=False, input_latency=(0.02, 0.04))
    ui = ("--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--lang=en-US")
    android = await evaluate(media, GROUPS, phone, "--lds-api-platform=android", *ui)
    assert abs(android["latency"]["min"] - 0.02) < 1e-4 and abs(android["latency"]["max"] - 0.04) < 1e-4, android
    desktop = await evaluate(media, GROUPS, phone, *ui)
    assert abs(desktop["latency"]["min"] - 0.01) < 1e-4, desktop  # a desktop Chrome's 10 ms floor


WEBRTC_CODECS = """(async () => {
  const video = {width: 640, height: 480, bitrate: 1e6, framerate: 30};
  const info = async (way) => Object.fromEntries(await Promise.all(['VP8', 'VP9', 'AV1', 'H264'].map(async (n) =>
    [n, (await navigator.mediaCapabilities[way]({type: 'webrtc', video: {...video, contentType: 'video/' + n}}))
      .supported])));
  return {send: RTCRtpSender.getCapabilities('video').codecs.map((c) => c.mimeType),
    receive: RTCRtpReceiver.getCapabilities('video').codecs.map((c) => [c.mimeType, c.sdpFmtpLine || '']),
    encoding: await info('encodingInfo'), decoding: await info('decodingInfo')};
})()"""


async def test_webrtc_video_codecs_are_lowered_to_the_devices(media):
    """0087 (media_devices-3): with --lds-webrtc-codecs the encoders and decoders offered are this build's that are the
    device's (by name and profile): VP8 alone to send, VP9 profile 0 alone to receive; RTX, RED and FEC stay. Media
    Capabilities' webrtc encodingInfo and decodingInfo say the same (QueryCodecSupport)."""
    needs("webrtc_codecs")
    import base64

    stock = await evaluate(media, WEBRTC_CODECS)
    assert "video/AV1" in stock["send"] and "video/VP9" in stock["send"], stock
    doc = {"send": [["VP8", ""]], "receive": [["VP9", "profile-id=0"]]}
    switch = "--lds-webrtc-codecs=" + base64.b64encode(json.dumps(doc).encode()).decode()
    seen = await evaluate(media, WEBRTC_CODECS, switch)
    assert {m for m in seen["send"] if m not in ("video/rtx", "video/red", "video/ulpfec", "video/flexfec-03")} == {
        "video/VP8"}, seen  # fmt: skip
    video = [c for c in seen["receive"] if c[0] not in ("video/rtx", "video/red", "video/ulpfec", "video/flexfec-03")]
    assert video == [["video/VP9", "profile-id=0"]], seen
    # MediaCapabilities' webrtc answers come from the same factories (QueryCodecSupport): they must not contradict
    assert stock["encoding"]["VP9"] and stock["encoding"]["AV1"] and stock["decoding"]["VP8"], stock
    assert seen["encoding"] == {"VP8": True, "VP9": False, "AV1": False, "H264": False}, seen
    assert seen["decoding"] == {"VP8": False, "VP9": True, "AV1": False, "H264": False}, seen


async def test_a_codec_the_device_lacks_does_not_decode(media):
    needs("codecs_deny_decode")
    if UNMADE:
        pytest.skip(f"this host's ffmpeg cannot make {sorted(UNMADE)}: {next(iter(UNMADE.values()))}")
    seen = await evaluate(media, DECODE, "--lds-codecs-deny=vp8,flac")
    assert seen["vp8"] not in ("frame", "timeout:configured") and seen["vp9"] == "frame", seen
    assert seen["flac"] == "EncodingError" and seen["wav"] is True, seen  # decodeAudioData (AudioFileReader)
    assert seen["video"].startswith("error"), seen
    plain = await evaluate(media, DECODE)
    assert (plain["vp8"], plain["flac"], plain["video"]) == ("frame", True, "playing"), plain  # the build's own


WHEEL = b"""<!doctype html><title>lds</title><body style="margin:0"><div style="height:50000px"></div><script>
window.wheels = []; addEventListener('wheel', (e) => wheels.push([e.deltaY, e.deltaMode, e.wheelDeltaY]))</script>"""


def mac() -> dict[str, object]:
    major = MANIFEST["chromium_version"].split(".")[0]
    ua = (f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
          "Safari/537.36")  # fmt: skip
    return {"user_agent": ua, "client_hints": {"platform": "macOS", "platform_version": "26.1.0"}}


async def test_a_mac_scrolls_a_tenth_of_a_line_a_notch(api, container, media):
    needs("wheel_mac")
    if not shutil.which("xdotool"):
        pytest.skip("needs xdotool for a real wheel notch")
    p, sock = await start(api, container, mac())
    try:
        x = await x_display(api, container, p["id"])
        if "DISPLAY" not in x:
            pytest.skip("no X display for a real wheel notch")
        url = f"http://127.0.0.1:{media}/wheel.html"
        assert (await control.call(sock, "navigate", {"url": url}))["ok"]
        await asyncio.sleep(1)
        xenv = {**os.environ, **x}

        async def xdo(*args: str) -> None:
            await asyncio.to_thread(subprocess.run, ["xdotool", *args], env=xenv, check=True, timeout=20)

        await xdo("mousemove", "300", "300")
        for _ in range(2):  # slow notches: no acceleration
            await xdo("click", "5")
            await asyncio.sleep(0.6)
        await xdo("click", "--repeat", "12", "--delay", "30", "5")  # about 30 notches a second
        await asyncio.sleep(1)
        wheels = await run(sock, "wheels")
        notch = 4.000244140625  # macOS: 0.1 line (0x199a in 16.16 fixed point) times Chrome's 40 px a line
        assert wheels[:2] == [[notch, 0, -120]] * 2, wheels
        fast = [w[0] / notch for w in wheels[2:]]  # whole multiples (Blink may coalesce two notches into one event)
        assert all(w[1] == 0 and w[2] % 120 == 0 for w in wheels) and all(k == round(k) >= 1 for k in fast), wheels
        assert max(fast) > 1, wheels  # accelerated
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        assert (report["params"]["wheel_delta"], report["accuracy"]["wheel_delta"]) == (PATCHED, "plausible")
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


SERIF_THAI = """(([names, text]) => {
  const draw = (font) => { const c = document.createElement('canvas'); c.width = 240; c.height = 48
    const g = c.getContext('2d', { willReadFrequently: true }); g.font = font; g.fillText(text, 2, 34)
    return Array.from(g.getImageData(0, 0, 240, 48).data).join() }
  const serif = draw('28px serif'), sans = draw('28px sans-serif')
  return Object.fromEntries(names.map((n) => [n, [draw(`28px "${n}"`) === serif, draw(`28px "${n}"`) === sans]]))
})"""


async def test_androids_fallback_for_serif_thai_is_fonts_xmls_serif_font(media, tmp_path):
    needs("font_fallback")
    from lds.runtime.browser import android_fonts

    lib = tmp_path / "library"
    lib.mkdir()
    af = android_fonts.resolve(16, android_fonts.catalog(16, lib))
    thai = {c[1]: c[0] for c in af.chain if c[2] == ["und-Thai"] and c[3]}  # the elegant family and its serif fonts
    if set(thai) != {"", "serif"} or "serif" not in af.names:
        pytest.skip("needs this host's NotoSansThai, NotoSerifThai and NotoSerif (fonts-noto-core)")
    conf = tmp_path / "fontconfig" / "fonts.conf"
    conf.parent.mkdir()
    conf.write_text(android_fonts.fontconfig(af, conf.parent))
    env = {"FONTCONFIG_FILE": str(conf)}
    arg = f"({SERIF_THAI})({json.dumps([list(thai.values()), 'ภาษาไทย'])})"
    android = await evaluate(media, arg, "--lds-font-platform=android",
                             f"--lds-font-fallback={android_fonts.fallback_switch(af)}", env=env)  # fmt: skip
    assert android == {thai["serif"]: [True, False], thai[""]: [False, True]}, android  # Skia: the serif fonts first
    fontconfig = await evaluate(media, arg, "--lds-font-platform=android", env=env)
    assert fontconfig[thai[""]] == [True, True], fontconfig  # fontconfig's rules: the sans family for both



BLOCK = """((names) => {
  const c = document.createElement('canvas').getContext('2d');
  const w = (f) => { c.font = '32px ' + f; return c.measureText('\u2581').width; };
  return {fallback: w('"LDS No Such Font"'), ...Object.fromEntries(names.map((n) => [n, w(JSON.stringify(n))]))};
})"""


async def test_a_windows_identitys_fallback_for_a_block_element_is_chrome_on_windows_choice(media, tmp_path):
    """Patch 0102 (font_fallback_win): with --lds-font-platform=win the character fallback tries Chrome on
    Windows' families first (fonts/win/font_fallback_win.cc): for U+2581 Lucida Sans Unicode (which lacks it), then
    the pan-Unicode list, whose MS PGothic has it. Windows' families stand in as DejaVu and Liberation fonts under
    Windows' names (closed set, aliases), from the set's own font directory: macOS and Windows have neither family nor
    fc-list (LDS_DEJAVU_DIR and LDS_LIBERATION_DIR name copies of their files). The two stand-ins with the character
    are swapped once: the switch's choice follows the name MS PGothic, while fontconfig's own sort (no switch) keeps
    one face whatever it is called (a tie the scan order breaks: Cambria's stand-in on Linux, MS PGothic's on macOS)."""
    needs("font_fallback_win")
    from lds.runtime.browser import emulation

    files = [DEJAVU / "DejaVuSerif.ttf", DEJAVU / "DejaVuSansMono.ttf", LIBERATION / "LiberationSans-Regular.ttf",
             LIBERATION / "LiberationSerif-Regular.ttf"]  # fmt: skip
    if missing := [str(f) for f in files if not f.is_file()]:
        pytest.skip(f"needs {missing} (fonts-dejavu-core, fonts-liberation; LDS_DEJAVU_DIR, LDS_LIBERATION_DIR)")
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    for f in files:
        shutil.copy(f, fonts)
    wins, owns = [], []
    for gothic, cambria in (("DejaVu Serif", "DejaVu Sans Mono"), ("DejaVu Sans Mono", "DejaVu Serif")):
        aliases = {"Times New Roman": "Liberation Serif", "Lucida Sans Unicode": "Liberation Sans",
                   "Tahoma": "Liberation Sans", "MS PGothic": gothic, "Cambria": cambria}  # fmt: skip
        conf = tmp_path / f"fontconfig-{len(wins)}" / "fonts.conf"
        conf.parent.mkdir()
        # the set's own directory alone: a Windows host has the real MS PGothic, Arial ... under these names
        text = emulation.fontconfig_conf(list(aliases), fonts, aliases, cache=conf.parent / "cache", library_only=True)
        conf.write_text(text, encoding="utf-8")
        arg = f"({BLOCK})({json.dumps(list(aliases))})"
        win = await evaluate(media, arg, "--lds-font-platform=win", env={"FONTCONFIG_FILE": str(conf)})
        assert win["fallback"] == win["MS PGothic"] != win["Cambria"], win  # Lucida Sans Unicode's stand-in lacks it
        own = await evaluate(media, arg, env={"FONTCONFIG_FILE": str(conf)})  # fontconfig's sort, as before
        assert own["fallback"] in (own["MS PGothic"], own["Cambria"]), own
        wins.append(win["fallback"])
        owns.append(own["fallback"])
    assert wins[0] != wins[1] and owns[0] == owns[1], (wins, owns)


SUFFIX = """(() => {
  const c = document.createElement('canvas').getContext('2d'), s = 'MlL₹▁₺₸ẞॿiIwmW';
  const w = (f) => { c.font = f; return c.measureText(s).width; };
  return {fallback: w('32px "LDS No Such Font"'), heavy: w('32px "Franklin Gothic Heavy"'),
    franklin900: w('900 32px "Franklin Gothic"'),
    narrow: w('32px "Arial Narrow"'), arial: w('32px Arial')};
})()"""


async def test_a_windows_identity_finds_a_family_by_its_weight_or_stretch_word_as_chrome_on_windows(media, tmp_path):
    """Patch 0104 (font_family_suffix_win): Chrome on Windows takes a family it does not have by its name
    less a DirectWrite weight or stretch word (font_cache_skia_win.cc): "Franklin Gothic Heavy" is Franklin
    Gothic at 900, "Arial Narrow" Arial condensed. Franklin Gothic and Arial stand in as DejaVu Serif and Liberation
    Sans from the set's own font directory (LDS_DEJAVU_DIR and LDS_LIBERATION_DIR off Linux, as the test above)."""
    needs("font_family_suffix_win")
    from lds.runtime.browser import emulation

    files = [DEJAVU / "DejaVuSerif.ttf", LIBERATION / "LiberationSans-Regular.ttf",
             LIBERATION / "LiberationSerif-Regular.ttf"]  # fmt: skip
    if missing := [str(f) for f in files if not f.is_file()]:
        pytest.skip(f"needs {missing} (fonts-dejavu-core, fonts-liberation; LDS_DEJAVU_DIR, LDS_LIBERATION_DIR)")
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    for f in files:
        shutil.copy(f, fonts)
    aliases = {"Franklin Gothic": "DejaVu Serif", "Arial": "Liberation Sans", "Times New Roman": "Liberation Serif"}
    conf = tmp_path / "fontconfig" / "fonts.conf"
    conf.parent.mkdir()
    # the set's own directory alone: a Windows host has the real MS PGothic, Arial ... under these names
    text = emulation.fontconfig_conf(list(aliases), fonts, aliases, cache=conf.parent / "cache", library_only=True)
    conf.write_text(text, encoding="utf-8")
    win = await evaluate(media, SUFFIX, "--lds-font-platform=win", env={"FONTCONFIG_FILE": str(conf)})
    assert win["heavy"] == win["franklin900"] != win["fallback"], win
    assert win["narrow"] == win["arial"] != win["fallback"], win
    own = await evaluate(media, SUFFIX, env={"FONTCONFIG_FILE": str(conf)})  # a Linux identity: neither name
    assert own["heavy"] == own["narrow"] == own["fallback"], own


async def test_a_windows_probe_can_exclude_a_synthetic_stretch_name(media, tmp_path):
    needs("font_suffix_exclusions")
    from lds.runtime.browser import emulation

    if not (LIBERATION / "LiberationSans-Regular.ttf").is_file():
        pytest.skip("needs fonts-liberation")
    aliases = {"Roboto": "Liberation Sans", "Times New Roman": "Liberation Serif"}
    conf = tmp_path / "fonts.conf"
    conf.write_text(emulation.fontconfig_conf(list(aliases), LIBERATION, aliases, cache=tmp_path / "cache",
                                             library_only=True))
    script = """(() => {
      const c = document.createElement('canvas').getContext('2d');
      const w = name => { c.font = `32px "${name}", "Times New Roman"`; return c.measureText('WimW').width };
      return {base: w("Roboto"), condensed: w("ROBOTO condensed"), fallback: w("LDS No Such Font")};
    })()"""
    win = await evaluate(media, script, "--lds-font-platform=win", "--lds-font-suffix-exclusions=Roboto Condensed",
                         env={"FONTCONFIG_FILE": str(conf)})
    assert win["condensed"] == win["fallback"] != win["base"], win


HINT_RELIANT = """(() => {
  const c = document.createElement('canvas').getContext('2d');
  c.font = '32px "PMingLiU-ExtB"';
  return [...'MlLiIwmW'].map((ch) => c.measureText(ch).width);
})()"""


async def test_a_hint_reliant_font_keeps_linear_advances_with_a_windows_identity(media, tmp_path):
    """Patch 0105 (hint_reliant_linear): PMingLiU-ExtB is hint-reliant (FreeType's "tricky" fonts), so
    Fontations hints it and rounded every advance to a whole pixel; Chrome on Windows (DirectWrite) measures its
    linear advances: M at 32 px 26.71875 (Chrome for Testing 158 on Windows). A Linux identity keeps the
    rounding, as Chrome on Linux. Needs Windows' mingliub.ttc (a Windows host's, or LDS_TEST_MINGLIUB)."""
    needs("hint_reliant_linear")
    from lds.runtime.browser import emulation

    windows = Path(os.environ.get("WINDIR", "/nonexistent")) / "Fonts" / "mingliub.ttc"
    src = Path(os.environ.get("LDS_TEST_MINGLIUB") or windows)
    if not src.is_file():
        pytest.skip("needs Windows' mingliub.ttc (a Windows host, or LDS_TEST_MINGLIUB)")
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copyfile(src, lib / "mingliub.ttc")
    conf = tmp_path / "fonts.conf"
    text = emulation.fontconfig_conf(["PMingLiU-ExtB"], lib, cache=tmp_path / "cache", library_only=True)
    conf.write_text(text, encoding="utf-8")
    win = await evaluate(media, HINT_RELIANT, "--lds-font-platform=win", env={"FONTCONFIG_FILE": str(conf)})
    assert win[0] == 26.71875 and any(w != round(w) for w in win), win
    own = await evaluate(media, HINT_RELIANT, env={"FONTCONFIG_FILE": str(conf)})
    assert all(w == round(w) for w in own) and own[0] == 27, own


DESIGN_ADVANCES = """(() => {
  const c = document.createElement('canvas').getContext('2d'), out = {};
  for (const f of ['Ink Free', 'Sitka Small']) {
    c.font = `32px "${f}"`;
    out[f] = [...'MlLiIwmW'].map((ch) => c.measureText(ch).width);
  }
  return out;
})()"""
# Chrome for Testing 158 on Windows (DirectWrite)
DIRECTWRITE_ADVANCES = {
    "Ink Free": [25.855987548828125, 6.399993896484375, 18.399993896484375, 6.9759979248046875, 21.215988159179688,
                 22.815994262695312, 23.967987060546875, 22.68798828125],
    "Sitka Small": [31.075546264648438, 11.135986328125, 19.982208251953125, 11.448883056640625, 13.013320922851562,
                    28.899551391601562, 30.591995239257812, 33.72088623046875],
}  # fmt: skip


async def test_a_windows_identity_measures_a_non_power_of_two_em_as_directwrite(media, tmp_path):
    """Patch 0106 (design_advances_win): Chrome on Windows scales a glyph's design advance (an HVAR delta
    rounded to a whole unit) by size / em in float; Fontations by FreeType's 16.16 factor, exact only for a power-of-two
    em: Ink Free (1000 units) and Sitka Small (Sitka's opsz 6 instance, 2250) measured up to 6/65536 px off each glyph.
    Other identities keep FreeType's scale. Needs Windows' Inkfree.ttf and SitkaVF.ttf (a Windows host's, or the
    directory LDS_TEST_WINDOWS_FONTS)."""
    needs("design_advances_win")
    from lds.runtime.browser import emulation

    src = Path(os.environ.get("LDS_TEST_WINDOWS_FONTS") or Path(os.environ.get("WINDIR", "/nonexistent")) / "Fonts")
    if not all((src / f).is_file() for f in ("Inkfree.ttf", "SitkaVF.ttf")):
        pytest.skip("needs Windows' Inkfree.ttf and SitkaVF.ttf (a Windows host, or LDS_TEST_WINDOWS_FONTS)")
    lib = tmp_path / "lib"
    lib.mkdir()
    for f in ("Inkfree.ttf", "SitkaVF.ttf"):
        shutil.copyfile(src / f, lib / f)
    # DirectWrite's family of the instance (windows_instance_rules, without its file test: paths differ per OS)
    small = (
        '  <match target="scan"><test name="style"><string>Small</string></test>'
        '<edit name="family" mode="append_last"><string>Sitka Small</string></edit></match>\n'
    )
    conf = tmp_path / "fonts.conf"
    text = emulation.fontconfig_conf(["Ink Free", "Sitka Small"], lib, cache=tmp_path / "cache", scan_rules=small,
                                     library_only=True)  # fmt: skip
    conf.write_text(text, encoding="utf-8")
    win = await evaluate(media, DESIGN_ADVANCES, "--lds-font-platform=win", env={"FONTCONFIG_FILE": str(conf)})
    assert win == DIRECTWRITE_ADVANCES, win
    # a Mac identity keeps FreeType's scale: Sitka at 32 px is its opsz 27.5 (Banner) instance there (0064's optical
    # size), 24.120758056640625 where DirectWrite's Banner M is 24.120880126953125; Ink Free, without fvar, already
    # took HarfBuzz's design advances (0033, CoreText's)
    mac = await evaluate(media, DESIGN_ADVANCES, "--lds-font-platform=mac", env={"FONTCONFIG_FILE": str(conf)})
    assert mac["Sitka Small"][0] == 24.120758056640625 and mac["Ink Free"] == win["Ink Free"], mac


GDI_ADVANCES = """(() => {
  const c = document.createElement('canvas').getContext('2d');
  return CELLS.map(([f, px, w, s]) => { c.font = `${w}${px}px "${f}"`; return [...s].map((ch) => c.measureText(ch).width); });
})()"""
# Chrome for Testing 158 on Windows (Windows Server 2025's files): family, size, weight,
# characters, widths
GDI_CELLS = [
    ["MS PGothic", "7", "", "ちよM", [7, 7, 5]], ["MS PGothic", "11", "", "MLIwあ", [8, 6, 3, 7, 10]],
    ["MS UI Gothic", "7", "", "えた", [5, 5]], ["MS Gothic", "13", "", "M中", [7, 14]],
    ["MS Gothic", "13", "bold ", "M中", [8, 15]], ["MS Gothic", "10.5", "", "M中", [6, 11]],
    ["MS Gothic", "10.5", "bold ", "M中", [7, 12]], ["Gulim", "15", "", "wW한", [10, 14, 15]],
    ["Gulim", "18", "", "¢µ", [11, 11]], ["Cambria", "12", "", "ɜбѩ", [6, 7, 10]],
    ["Cambria", "14.666667", "", "Mw", [11.954193115234375, 11.3529052734375]],
    ["SimSun-ExtB", "13", "", "M", [6.5]], ["SimSun-ExtB", "13", "bold ", "M", [6.75390625]],
    ["Cambria", "16", "bold ", "M▁", [14, 14]],
]  # fmt: skip


async def test_a_windows_identity_measures_bitmap_strike_fonts_as_gdi(media, tmp_path):
    """Patch 0107 (gdi_advances_win): Chrome on Windows measures a font with embedded bitmap strikes in GDI's
    whole pixels at a size where Skia's SkScalerContext_DW takes GDI-classic metrics (a strike in the size's gasp range;
    SimSun-ExtB's fail Skia's unswapped glyph-range test), and keeps DirectWrite's bold simulation for such a font: a
    fixed-pitch font's half and full widths (MS Gothic's 中 at 13 px is 14, twice its M), the bitmap's advance where
    LTSH or head's flags say the advance does not scale (MS PGothic's ち at 7 px), else the linear one rounded (its M
    at 11 px, 8 where the strike has 7), the TrueType instructions' where no bitmap is (Gulim's ¢ at 18 px, Cambria's
    б at 12), a fractional size's pixels at the rounded size scaled back (MS Gothic at 10.5 px), one pixel more or 1/50
    em for the bold simulation of a face matched for a bold weight it lacks (not for bold Cambria's ▁, which Blink
    takes from the family's regular face). A Linux identity keeps FreeType's rules. Needs Windows' msgothic.ttc,
    gulim.ttc, cambria.ttc, cambriab.ttf and simsunb.ttf (a Windows host's, or the directory LDS_TEST_WINDOWS_FONTS)."""
    needs("gdi_advances_win")
    from lds.runtime.browser import emulation

    src = Path(os.environ.get("LDS_TEST_WINDOWS_FONTS") or Path(os.environ.get("WINDIR", "/nonexistent")) / "Fonts")
    files = ("msgothic.ttc", "gulim.ttc", "cambria.ttc", "cambriab.ttf", "simsunb.ttf")
    if not all((src / f).is_file() for f in files):
        pytest.skip("needs Windows' msgothic, gulim, cambria (and its bold) and simsunb (or LDS_TEST_WINDOWS_FONTS)")
    lib = tmp_path / "lib"
    lib.mkdir()
    for f in files:
        shutil.copyfile(src / f, lib / f)
    conf = tmp_path / "fonts.conf"
    families = sorted({c[0] for c in GDI_CELLS})
    conf.write_text(emulation.fontconfig_conf(families, lib, cache=tmp_path / "cache", library_only=True), "utf-8")
    js = GDI_ADVANCES.replace("CELLS", json.dumps([c[:4] for c in GDI_CELLS], ensure_ascii=False))
    win = await evaluate(media, js, "--lds-font-platform=win", env={"FONTCONFIG_FILE": str(conf)})
    assert win == [c[4] for c in GDI_CELLS], win
    own = await evaluate(media, js, env={"FONTCONFIG_FILE": str(conf)})
    assert own[3:5] == [[7, 13], [7, 13]], own  # MS Gothic at 13 px: no DBCS doubling, no bold simulation


PHOTO = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const [t] = s.getVideoTracks(); await new Promise((r) => setTimeout(r, 500));
  const c = t.getCapabilities(), st = t.getSettings(), ic = new ImageCapture(t);
  const pc = await ic.getPhotoCapabilities(), ps = await ic.getPhotoSettings();
  const range = (r) => r ? [r.min, r.max, r.step] : null;
  const out = {first: [st.width, st.height, st.frameRate, st.resizeMode], iso: range(c.iso), isoNow: st.iso ?? null,
    zoom: range(c.zoom), torch: c.torch ?? null, redEye: pc.redEyeReduction, photoW: range(pc.imageWidth),
    fill: pc.fillLightMode ?? null, photoNow: [ps.imageWidth, ps.imageHeight]};
  t.stop(); return out;
})()"""


async def test_a_file_camera_has_the_devices_default_and_photo_state(media, tmp_path):
    """P5 (0067 with page 7's camera_default, 0096): the Pixel 9a's back camera as its capture read it: getUserMedia's
    default is its 640x480 at 30 fps (Chrome's, the first mode), its ISO, zoom (Android's pan-tilt-zoom grant),
    torch, red eye reduction, fill light and photo sizes around the track's; a MacBook's photo is the track's size."""
    needs("camera_photo")
    from lds.devicelab.resolve import camera_photos
    from lds.media.cameras.manager import file_cameras_switch
    from tests.unit.test_camera_photo_aac import BACK, MAC, MAC_DEFAULT, MAC_MODES, PIXEL_DEFAULT, PIXEL_MODES

    feed = tmp_path / "feed.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1",
                    "-f", "mjpeg", str(feed)], check=True)  # fmt: skip
    photo = camera_photos(PIXEL_MODES, PIXEL_DEFAULT)[BACK]
    modes = [[640, 480, 30], [4000, 3000, 30], [640, 480, 60]]
    switch = file_cameras_switch(str(feed), BACK, "environment", [], modes, photo)
    seen = await evaluate(media, PHOTO, switch, "--use-fake-ui-for-media-stream", "--lds-api-platform=android")
    assert seen["first"] == [640, 480, 30, "none"], seen
    assert seen["iso"] == [29, 7276, 1] and seen["isoNow"] == 100 and seen["zoom"] == [1, 8, 0.1], seen
    assert seen["torch"] is True and seen["redEye"] == "controllable" and seen["fill"] == ["off", "auto", "flash"], seen
    assert seen["photoW"] == [1920, 4000, 1] and seen["photoNow"] == [640, 480], seen
    mac = camera_photos(MAC_MODES, MAC_DEFAULT)[MAC]
    switch = file_cameras_switch(str(feed), MAC, None, [], [[640, 480, 30], [1280, 720, 30]], mac)
    seen = await evaluate(media, PHOTO, switch, "--use-fake-ui-for-media-stream")
    assert seen["first"] == [640, 480, 30, "none"] and seen["iso"] is None and seen["zoom"] is None, seen
    assert seen["redEye"] == "never" and seen["photoW"] == [640, 640, 0] and seen["fill"] is None, seen


CONTROLS = """(async ([constraints]) => {
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const [t] = s.getVideoTracks(); await new Promise((r) => setTimeout(r, 500));
  const out = {capabilities: t.getCapabilities(), settings: t.getSettings(), applied: []};
  for (const c of constraints) {
    try { await t.applyConstraints(c); out.applied.push(['ok', t.getSettings()]); }
    catch (e) { out.applied.push([e.name, e.constraint ?? null]); }
  }
  t.stop(); return out;
})"""


async def test_a_file_camera_has_every_control_of_the_device(media, tmp_path):
    """Round 12: each Pixel 9a camera's ImageCapture controls in getCapabilities() and getSettings() are the
    capture's (the verify row's view), and applyConstraints() takes a value within a range or a listed mode and
    getSettings() shows it, while a value outside or an unlisted mode is OverconstrainedError, as on the device."""
    needs("camera_photo")
    from lds.devicelab.resolve import camera_photos, chromium_photo, photo_state
    from lds.media.cameras.manager import file_cameras_switch
    from tests.unit.test_camera_photo_aac import BACK, FRONT, PIXEL_DEFAULT, PIXEL_MODES

    feed = tmp_path / "feed.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x480:rate=30", "-t", "1",
                    "-f", "mjpeg", str(feed)], check=True)  # fmt: skip
    photos = camera_photos(PIXEL_MODES, PIXEL_DEFAULT)
    asks = [{"iso": 400}, {"zoom": 2.5}, {"exposureMode": "manual"}, {"iso": {"exact": 99999}},
            {"focusMode": {"exact": "single-shot"}}, {"advanced": [{"colorTemperature": 5000}]}]  # fmt: skip
    for label, facing in ((FRONT, "user"), (BACK, "environment")):
        want = chromium_photo(photos[label]) or {}
        switch = file_cameras_switch(str(feed), label, facing, [], [[640, 480, 30]], want)
        seen = await evaluate(media, f"({CONTROLS})({json.dumps([asks])})", switch, "--use-fake-ui-for-media-stream",
                              "--lds-api-platform=android")  # fmt: skip
        shown = photo_state(seen) or {}
        assert shown == {k: x for k, x in want.items() if k != "photo"}, (label, shown)
        (iso, s1), (zoom, s2), (manual, s3), over_iso, over_focus, (adv, s4) = seen["applied"]
        assert (iso, s1["iso"], zoom, s2["zoom"], manual, s3["exposureMode"]) == ("ok", 400, "ok", 2.5, "ok", "manual")
        assert over_iso == ["OverconstrainedError", "iso"], over_iso
        focus = want["capabilities"].get("focusMode") or []
        assert over_focus == (["ok", over_focus[1]] if "single-shot" in focus else ["OverconstrainedError", "focusMode"])
        if "colorTemperature" in want["capabilities"]:
            assert adv == "ok" and s4["colorTemperature"] == 5000, (label, s4)
        else:  # Chrome's ImageCapture refuses an advanced set naming a control the camera lacks
            assert [adv, s4] == ["OverconstrainedError", "colorTemperature"], (label, adv, s4)


RECORD_AAC = """(async () => {
  const type = 'audio/mp4; codecs="mp4a.40.2"', supported = MediaRecorder.isTypeSupported(type);
  if (!supported) return {supported};
  const s = await navigator.mediaDevices.getUserMedia({audio: true}), mr = new MediaRecorder(s, {mimeType: type});
  const chunks = []; mr.ondataavailable = (e) => chunks.push(e.data);
  mr.start(250); await new Promise((r) => setTimeout(r, 1500)); await new Promise((r) => { mr.onstop = r; mr.stop(); });
  s.getTracks().forEach((t) => t.stop());
  const blob = new Blob(chunks, {type}), ctx = new OfflineAudioContext(1, 48000, 48000);
  let decoded = null;
  try { decoded = (await ctx.decodeAudioData(await blob.arrayBuffer())).duration } catch (e) { decoded = e.name }
  return {supported, mime: mr.mimeType, size: blob.size, decoded};
})()"""


async def test_mediarecorder_records_aac_for_a_mac_identity(media, tmp_path):
    """P5 (0097): with Chrome's PlatformAudioEncoder (LDS turns it on for a macOS, Windows or Android identity) this
    Linux build records MediaRecorder's AAC with FFmpeg's encoder, as Chrome on a Mac with AudioToolbox; without it
    the type is unsupported, as in Chrome on Linux."""
    needs("aac_encoder")
    from lds.media.audio import audio_devices_switch

    tone = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t",
                    "1", str(tone)], check=True)  # fmt: skip
    switch = audio_devices_switch([("Mic", str(tone))], [], 48000, 1, default_named=True)
    ui = ("--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required")
    seen = await evaluate(media, RECORD_AAC, switch, *ui, "--enable-features=PlatformAudioEncoder")
    assert seen["supported"] is True and seen["mime"].startswith("audio/mp4"), seen
    assert seen["size"] > 4000 and isinstance(seen["decoded"], float) and seen["decoded"] > 1.0, seen
    if sys.platform.startswith("linux"):  # Chrome on Windows and macOS records AAC with its platform's encoder
        assert (await evaluate(media, RECORD_AAC, switch, *ui)) == {"supported": False}


ECHO = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({audio: true}), [t] = s.getAudioTracks();
  const c = t.getCapabilities(), out = {echo: c.echoCancellation, channels: [c.channelCount.min, c.channelCount.max],
    now: t.getSettings().channelCount};
  s.getTracks().forEach((x) => x.stop()); return out;
})()"""


async def test_an_android_microphone_has_the_phones_echo_modes_and_channels(media, tmp_path):
    """P5 (0098): the Pixel 9a's microphone: echoCancellation [true, false, "all"] (the platform's echo canceller, no
    "remote-only" on Android), channelCount 1 to 2 and 1 with processing on; a Mac's lists "remote-only" and "all"."""
    needs("audio_echo_modes")
    from lds.media.audio import audio_devices_switch

    tone = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t",
                    "1", "-ac", "2", str(tone)], check=True)  # fmt: skip
    ui = "--use-fake-ui-for-media-stream"
    phone = audio_devices_switch([("Default", str(tone))], [], 48000, 2, default_named=False, echo_canceller=True)
    seen = await evaluate(media, ECHO, phone, ui, "--lds-api-platform=android")
    assert seen == {"echo": [True, False, "all"], "channels": [1, 2], "now": 1}, seen
    mac = audio_devices_switch([("Mic", str(tone))], [], 48000, 1, default_named=True, echo_canceller=True)
    seen = await evaluate(media, ECHO, mac, ui, "--lds-api-platform=mac")
    assert seen["echo"] == [True, False, "remote-only", "all"], seen
