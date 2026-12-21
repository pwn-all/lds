"""Virtual microphone and speakers in Chromium: names pages see, sound that really flows, a stream that drops."""

import asyncio
import shutil

import pytest

from lds.runtime import control
from tests.conftest import chromium_or_skip

pytestmark = [pytest.mark.chromium,
              pytest.mark.skipif(shutil.which("pulseaudio") is None or shutil.which("ffmpeg") is None,
                                 reason="pulseaudio or ffmpeg missing")]

# Raw samples (MediaStreamTrackProcessor): independent of AudioContext autoplay rules; no voice processing.
LISTEN = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: false, noiseSuppression: false,
                                                               autoGainControl: false}});
  const track = s.getAudioTracks()[0];
  const reader = new MediaStreamTrackProcessor({track}).readable.getReader();
  let peak = 0, frames = 0; const slots = [];
  const start = performance.now(), end = start + 2500;
  while (performance.now() < end) {
    const {value} = await reader.read();
    const buf = new Float32Array(value.numberOfFrames);
    value.copyTo(buf, {planeIndex: 0, format: "f32-planar"});
    // the level per 250 ms: Chrome's capture path first delivers what it buffered earlier
    const slot = Math.floor((performance.now() - start) / 250);
    let m = 0; for (const v of buf) m = Math.max(m, Math.abs(v));
    slots[slot] = Math.max(slots[slot] || 0, m);
    if (performance.now() - start > 1500) peak = Math.max(peak, m);
    frames += value.numberOfFrames; value.close();
  }
  const settings = track.getSettings();
  const label = track.label; track.stop();
  const devs = await navigator.mediaDevices.enumerateDevices();
  const ac = new AudioContext(); const output = [ac.sampleRate, ac.destination.maxChannelCount]; ac.close();
  return {label, peak, frames, slots, sampleRate: settings.sampleRate, output,
          inputs: devs.filter(d => d.kind === "audioinput").map(d => d.label),
          outputs: devs.filter(d => d.kind === "audiooutput").map(d => d.label)};
})()"""


async def started(api, lab, media, environment=None):
    p = (await api.post("/profiles", json={"name": "mic", "media": media, "environment": environment,
                                           "permissions": {"microphone": "granted"}})).json()
    assert p["validation_state"] != "invalid", p["validation"]
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["status"] == "RUNNING", r.text
    return p["id"]


async def listen(api, container, lab, pid):
    sock = container.browsers.socket_path(pid)
    # getUserMedia needs a secure context; http://127.0.0.1 is one
    assert (await control.call(sock, "navigate", {"url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])}))["ok"]
    return await control.call(sock, "evaluate", {"expression": LISTEN}, timeout=60)


async def build_features(container) -> set[str]:
    from lds.models.orm import Profile

    build = await container.browsers.resolve_build(Profile())
    return set((build.lds_patch or {}).get("features", []))


async def test_named_microphone_and_speakers_carry_a_tone(api, container, lab):
    chromium_or_skip()
    await lab.start_ip_echo()
    pid = await started(api, lab, {"microphone": "virtual", "microphone_label": "Microphone (USB Audio)",
                                   "speakers_label": "Speakers (USB Audio)",
                                   "microphone_source": {"kind": "tone", "frequency": 440}})
    try:
        got = await listen(api, container, lab, pid)
        # Chrome lists the default device first ("Default" on Linux), then the device under its name
        assert "Microphone (USB Audio)" in got["inputs"] and got["sampleRate"] == 48000, got
        assert "Speakers (USB Audio)" in got["outputs"], got  # real computers have an audio output
        assert got["peak"] > 0.05 and got["frames"] > 24000, got  # sound, not silence, in real time
        status = (await api.get(f"/profiles/{pid}/runtime")).json()["audio"]
        features = await build_features(container)
        if {"audio_devices", "audio_live"} <= features:
            # Patch 0066 loops a rendered WAV in-engine without VirtualAudio; with no audio_output set, 0068 gives
            # the engine the format the profile's PulseAudio server had, not this host's default output
            assert got["output"] == [48000, 2], got  # a mono microphone does not make the speakers mono
            assert status is None, status
        elif "audio_devices" in features:  # 0066 alone: AudioContext uses this host's output
            assert got["output"] in ([48000, 2], [44100, 2]), got  # a sound device's, or Chromium's fallback
            assert status is None, status
        else:
            assert got["output"] == [48000, 2], got  # a mono microphone does not make the speakers mono
            assert status["state"] == "playing" and status["fed_s"] > 1, status
    finally:
        await api.post(f"/profiles/{pid}/stop")


async def test_audio_output_format_with_a_virtual_microphone(api, container, lab):
    chromium_or_skip()
    await lab.start_ip_echo()
    pid = await started(api, lab, {"microphone": "virtual", "microphone_label": "Microphone (USB Audio)",
                                   "microphone_source": {"kind": "tone", "frequency": 440}},
                        {"audio_output": {"sample_rate": 44100, "channels": 6}})
    try:
        got = await listen(api, container, lab, pid)
        assert got["output"] == [44100, 6], got  # the output format comes from the profile
        assert "Microphone (USB Audio)" in got["inputs"] and got["peak"] > 0.05, got  # the mono mic still sounds
        # With patch 0066 (audio_devices), the microphone keeps its own sample_rate (48000) independently of the
        # output format; on PulseAudio, input and output share the server's default-sample-rate (44100).
        expected_rate = 48000 if "audio_devices" in await build_features(container) else 44100
        assert got["sampleRate"] == expected_rate, got
    finally:
        await api.post(f"/profiles/{pid}/stop")


async def test_stream_source_and_a_stream_that_drops(api, container, lab, tmp_path):
    import math
    import struct

    chromium_or_skip()
    await lab.start_ip_echo()
    rate = 48000
    tone = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 880 * i / rate))) for i in range(rate // 10))
    header = (b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
              + b"data" + struct.pack("<I", 0xFFFFFFFF))  # an open-ended WAV, as live streams send
    live = asyncio.Event()
    live.set()
    clients = []

    async def serve(r, w):  # a live audio stream: 100 ms of audio every 100 ms while `live`
        clients.append(w)
        await r.readuntil(b"\r\n\r\n")
        w.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/wav\r\n\r\n" + header)
        while live.is_set():
            w.write(tone)
            await w.drain()
            await asyncio.sleep(0.1)
        w.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/live.wav"
    pid = await started(api, lab, {"microphone": "virtual", "microphone_source": {"kind": "stream", "url": url}})
    try:
        got = await listen(api, container, lab, pid)
        assert got["peak"] > 0.05 and clients, got
        live.clear()  # the stream goes away
        server.close()
        await asyncio.sleep(2.5)  # what was buffered (about a second) plays out
        assert (await api.get(f"/profiles/{pid}/runtime")).json()["audio"]["buffered_s"] < 0.1
        dropped = await listen(api, container, lab, pid)
        # silence, not a dead microphone: frames keep coming in real time and the signal is gone
        quiet = [s < 0.01 for s in dropped["slots"]]
        assert dropped["frames"] > 96000 and all(quiet[-3:]) and sum(quiet) >= 0.7 * len(quiet), str(dropped)
        status = (await api.get(f"/profiles/{pid}/runtime")).json()["audio"]
        assert status["state"] == "reconnecting", status  # ffmpeg retries the source; restarts once it gives up
    finally:
        await api.post(f"/profiles/{pid}/stop")
