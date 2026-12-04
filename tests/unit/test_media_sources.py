"""Media library, camera/microphone sources and their validation (no browser needed)."""

import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from lds.media.audio import audio_devices_switch, render_wav, source_input_args
from lds.media.cameras.pipeline import input_args
from lds.schemas.camera import CameraSettings, MediaSource
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import AudioSource, MediaConfig
from lds.services.consistency import Context, validate

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")


def test_stream_sources_and_their_ffmpeg_inputs():
    s = MediaSource(kind="stream", url="https://cam.example/live.m3u8")
    args = input_args(s, CameraSettings())
    assert "-reconnect" in args and args[args.index("-protocol_whitelist") + 1] == "http,https,tcp,tls,crypto"
    assert input_args(MediaSource(kind="stream", url="srt://10.0.0.5:9000"), CameraSettings())[-1] == "srt://10.0.0.5:9000"
    for bad in ("file:///etc/passwd", "ftp://x/y", "https://x/a b"):
        with pytest.raises(ValidationError):
            MediaSource(kind="stream", url=bad)
    a = source_input_args(AudioSource(kind="stream", url="http://radio.example:8000/live"), 48000)
    assert a[a.index("-probesize") + 1] == "65536" and a[-1] == "http://radio.example:8000/live"
    assert source_input_args(AudioSource(kind="stream", url="rtsp://x/mic"), 48000)[-3:] == ["tcp", "-i", "rtsp://x/mic"]
    assert source_input_args(AudioSource(kind="tone", frequency=1000), 44100)[-1] == "sine=frequency=1000:sample_rate=44100"
    mp3 = f"{Path('/').resolve()}a.mp3"  # absolute on this OS (Windows: a drive's root)
    assert source_input_args(AudioSource(kind="file", path=mp3, loop=False), 48000) == ["-i", mp3]


def test_virtual_microphone_config():
    with pytest.raises(ValidationError):
        MediaConfig(microphone="virtual")  # needs a source
    with pytest.raises(ValidationError):
        MediaConfig(microphone="virtual", microphone_source=AudioSource(), microphone_label="Mic'); x")
    with pytest.raises(ValidationError):
        AudioSource(kind="file", path="relative.wav")
    with pytest.raises(ValidationError):
        MediaConfig(microphone="virtual", microphone_source=AudioSource(), sample_rate=22050)
    m = MediaConfig(microphone="virtual", microphone_source=AudioSource(kind="stream", url="udp://239.0.0.1:5004"),
                    microphone_label="Microphone Array (Realtek(R) Audio)")
    assert m.channels == 1 and m.sample_rate == 48000


def test_validator_rules_for_the_virtual_microphone():
    def codes(**ctx):
        r = validate(BrowserEnvironmentConfig(), Context(runtime="chromium", isolation="process",
                                                         build_version="157.0.8103.78", **{"host": "linux", **ctx}))
        return {i["code"] for i in r.issues}

    assert "pulseaudio_missing" in codes(virtual_microphone=True, pulseaudio_available=False)
    assert "pulseaudio_missing" not in codes(virtual_microphone=True, pulseaudio_available=True)
    assert "virtual_mic_with_fake_capture" in codes(virtual_microphone=True, pulseaudio_available=True,
                                                    camera_backend="chromium_fake_capture")
    assert "virtual_mic_with_fake_capture" not in codes(virtual_microphone=True, pulseaudio_available=True,
                                                        camera_backend="v4l2loopback")
    assert "virtual_mic_with_fake_capture" not in codes(virtual_microphone=True, pulseaudio_available=True,
                                                        camera_backend="chromium_fake_capture",
                                                        build_patch={"features": ["file_cameras"]})  # 0065

    assert "pulseaudio_missing" not in codes(virtual_microphone=True, build_patch={"features": ["audio_devices"]},
                                             host="macos")  # 0066: the engine plays the microphone's WAV
    assert "pulseaudio_missing" in codes(virtual_microphone=True, microphone_stream=True, host="macos",
                                         build_patch={"features": ["audio_devices"]})  # a stream still needs it


@needs_ffmpeg
async def test_the_virtual_microphone_as_the_wav_chromium_plays(tmp_path):
    """Patch 0066: a tone or silence one second, a file whole, at the profile's rate and channels."""
    import base64
    import json
    import wave

    tone = await render_wav(AudioSource(kind="tone", frequency=440), tmp_path / "t.wav", 48000, 1)
    with wave.open(str(tone)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (48000, 1, 2, 48000)
    quiet = await render_wav(AudioSource(kind="silence"), tmp_path / "s.wav", 44100, 2)
    with wave.open(str(quiet)) as w:
        assert (w.getframerate(), w.getnchannels()) == (44100, 2) and set(w.readframes(100)) == {0}
    switch = audio_devices_switch([("Микрофон MacBook Air (Built-in)", str(tone))], ["Динамики"], 48000, 1,
                                  default_named=True)
    doc = json.loads(base64.b64decode(switch.split("=", 1)[1]))
    assert doc == {"inputs": [{"name": "Микрофон MacBook Air (Built-in)", "file": str(tone)}], "outputs": ["Динамики"],
                   "sample_rate": 48000, "channels": 1, "default_named": True}


@needs_ffmpeg
async def test_media_library_upload_replace_and_guarded_delete(api, tmp_path):
    def make(name, *lavfi):
        p = tmp_path / name
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", *lavfi, str(p)], check=True)
        return p.read_bytes()

    photo = make("a.png", "color=red:size=320x240", "-frames:v", "1")
    # AAC: FFmpeg's own encoder, in every build (one without LAME, as the Mac's from source, has no MP3 encoder)
    voice = make("v.m4a", "sine=frequency=300:duration=1")
    r = await api.post("/media", files={"file": ("../../etc/x.png", photo)})
    assert r.status_code == 201
    entry = r.json()
    assert entry["name"] == "x.png" and entry["kind"] == "image" and entry["width"] == 320  # no path traversal
    again = (await api.post("/media", files={"file": ("x.png", photo)})).json()
    assert again["name"] == "x (1).png"  # never overwrites by accident
    audio = (await api.post("/media", files={"file": ("voice.m4a", voice)})).json()
    assert audio["kind"] == "audio" and audio["sample_rate"] and audio["duration"] > 0.5
    assert (await api.post("/media", files={"file": ("bad.png", b"not an image")})).status_code == 400
    assert (await api.post("/media", files={"file": ("tool.sh", b"#!/bin/sh")})).status_code == 415
    names = [m["name"] for m in (await api.get("/media")).json()]
    assert names == ["voice.m4a", "x (1).png", "x.png"]
    # replacing keeps the name; a different kind is refused
    assert (await api.put("/media/x.png", files={"file": ("new.png", make("b.png", "color=blue:size=640x480",
                                                                          "-frames:v", "1"))})).json()["width"] == 640
    assert (await api.put("/media/x.png", files={"file": ("v.m4a", voice)})).status_code == 415
    assert (await api.get("/media/x.png")).content[:4] == b"\x89PNG"
    # a file a profile's microphone plays cannot be deleted
    p = (await api.post("/profiles", json={"name": "talks", "media": {
        "microphone": "virtual", "microphone_source": {"kind": "file", "path": audio["path"]}}})).json()
    r = await api.delete("/media/voice.m4a")
    assert r.status_code == 409 and "talks" in r.json()["message"]
    await api.delete(f"/profiles/{p['id']}")
    assert (await api.delete("/media/voice.m4a")).status_code == 200
    assert (await api.get("/media/..%2Fmaster.key")).status_code in {400, 404}


def test_the_live_microphones_ring_as_the_engines_read_it(tmp_path):
    """Patch 0068/0063: AudioRing's header and frames, read back as LdsAudioRing / LDSAudioRing read them; it wraps."""
    import base64
    import json
    import struct

    from lds.media.audio import AudioRing

    ring = AudioRing(tmp_path / "mic.ring", 1000, 2, seconds=1)  # 1000 frames of 4 bytes
    chunk = b"".join(struct.pack("<hh", i, -i) for i in range(600))
    ring.write(chunk)
    ring.write(chunk)  # frames 600..1199: the last 200 wrap to the start
    data = (tmp_path / "mic.ring").read_bytes()
    assert struct.unpack_from("<4sIIIIIQ", data) == (b"LDSA", 1, 1000, 2, 1000, 0, 1200)
    frames = data[32:]
    assert len(frames) == 4000
    assert struct.unpack_from("<hh", frames, 4 * 599) == (599, -599)  # the first write's last frame
    assert struct.unpack_from("<hh", frames, 4 * 600) == (0, 0)  # the second's first, at 600
    assert struct.unpack_from("<hh", frames, 4 * 199) == (599, -599)  # its last, wrapped to 199
    ring.close()
    switch = audio_devices_switch([("Mic", "/x.wav"), ("USB", "/x.wav")], [], 48000, 1, default_named=False,
                                  live=str(tmp_path / "mic.ring"), output={"sample_rate": 44100, "channels": 2})
    doc = json.loads(base64.b64decode(switch.split("=", 1)[1]))
    assert doc["inputs"] == [{"name": "Mic", "live": str(tmp_path / "mic.ring")},
                             {"name": "USB", "live": str(tmp_path / "mic.ring")}]  # fmt: skip
    assert doc["output"] == {"sample_rate": 44100, "channels": 2}


async def test_a_ring_microphone_needs_no_pulseaudio(tmp_path):
    """VirtualAudio with a ring: no audio server started, the feeder writes silence (and the source) into the ring."""
    import asyncio
    import struct

    from lds.media.audio import VirtualAudio

    audio = VirtualAudio(tmp_path / "a", {"microphone_source": {"kind": "silence"}, "sample_rate": 8000,
                                          "channels": 1, "ring": str(tmp_path / "a" / "mic.ring")})  # fmt: skip
    assert await audio.start() == {}
    await asyncio.sleep(0.2)
    written = struct.unpack_from("<Q", (tmp_path / "a" / "mic.ring").read_bytes(), 24)[0]
    assert written >= 160 * 5 and written % 160 == 0  # 20 ms ticks of 160 frames at 8 kHz
    assert audio.pa is None
    await audio.stop()
    assert not (tmp_path / "a").exists()
