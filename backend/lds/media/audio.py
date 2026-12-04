"""Virtual microphone and speakers of a profile, on every OS: the engine itself plays them (Chromium patches
0066/0068, WebKit 0058/0063). A live source (a stream) reaches it through an AudioRing, a ring file the engine maps;
only an engine build without them gets a PulseAudio server of its own (Linux: no root, no host audio).

Like a real microphone it never stalls: a feeder writes 20 ms of audio every 20 ms — what ffmpeg decoded from the
file or stream, or silence while the source connects, reconnects or has ended.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import mmap
import os
import shutil
import struct
import wave
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.core.logging import get_logger
from lds.media import FFMPEG_HINT, ffmpeg_tool
from lds.media.cameras.pipeline import stream_input_args
from lds.schemas.profile import AudioSource

try:
    import fcntl
except ImportError:  # Windows: no PulseAudio there either; render_wav still works
    fcntl = None  # type: ignore[assignment]

log = get_logger(__name__)

_TICK = 0.02


def source_input_args(src: AudioSource, rate: int) -> list[str]:
    if src.kind == "file":
        return [*(["-stream_loop", "-1"] if src.loop else []), "-i", str(src.path)]
    if src.kind == "stream":
        url = str(src.url)
        # a live source: start after half a second of probing, not ffmpeg's default 5 s / 5 MB
        live = ["-probesize", "65536", "-analyzeduration", "500000", "-fflags", "nobuffer"]
        if url.startswith(("rtsp://", "rtsps://")):
            return [*live, "-rtsp_transport", "tcp", "-i", url]
        return [*live, *stream_input_args(url), "-i", url]
    if src.kind == "tone":
        return ["-f", "lavfi", "-i", f"sine=frequency={src.frequency}:sample_rate={rate}"]
    raise ValueError(src.kind)


async def render_wav(src: AudioSource, out: Path, rate: int, channels: int) -> Path:
    """Patch 0066: the virtual microphone's source as the WAV that Chromium loops (FileSource): a file whole (up to
    10 minutes), a tone or silence one second (a whole number of periods: the loop has no seam). Not a stream.
    shortcut: a file loops even with loop=False; pass a loop flag in --lds-audio-devices if anyone needs it."""
    if src.kind == "silence":
        args = ["-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=mono", "-t", "1"]
    elif src.kind == "tone":
        args = [*source_input_args(src, rate), "-t", "1"]
    elif src.kind == "file":
        args = ["-i", str(src.path), "-t", "600"]
    else:
        raise ValueError(src.kind)
    ffmpeg = ffmpeg_tool()
    if not ffmpeg:
        raise LdsError("ffmpeg_missing", "ffmpeg is not installed", hint=FFMPEG_HINT)
    proc = await asyncio.create_subprocess_exec(
        ffmpeg, "-nostdin", "-loglevel", "error", "-y", *args, "-ac", str(channels), "-ar", str(rate),
        "-c:a", "pcm_s16le", str(out), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    _, err = await proc.communicate()
    if proc.returncode != 0:
        tail = err.decode(errors="replace")[-300:]
        raise LdsError("microphone_file_unreadable", f"ffmpeg could not read the microphone's source: {tail}")
    return out


def silent_wav(out: Path, rate: int = 48000) -> Path:
    """One second of digital silence, 16-bit mono, which patch 0066 loops: a class microphone (no ffmpeg needed)."""
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(2 * rate))
    return out


def audio_devices_switch(
    inputs: list[tuple[str, str]],
    outputs: list[str],
    rate: int,
    channels: int,
    *,
    default_named: bool,
    live: str | None = None,
    output: dict[str, Any] | None = None,
    groups: dict[str, int] | None = None,
    communications: bool = False,
    input_latency: tuple[float, float] | None = None,
    echo_canceller: bool = False,
) -> str:
    """--lds-audio-devices (patch 0066): microphones as (name, WAV file), speakers by name, the first the default:
    "Default - <name>" as Chrome on macOS and Windows writes it (`default_named`), else "Default" (Android, Linux).
    Patch 0068: `live` is the AudioRing every microphone plays instead (their files unused), `output` the profile's
    output format {sample_rate, channels}, silent; patch 0085: its "output_latency" (seconds, AudioContext.
    outputLatency), the devices' groupId classes by name (`groups`) and Chrome on Windows's "Communications" entries
    (only for a build with audio_device_groups / audio_output_latency: older ones refuse the keys). Patch 0098:
    `echo_canceller`, the platform's echo canceller (echoCancellation "all"; a build with audio_echo_modes)."""

    def grouped(name: str, doc: dict[str, Any]) -> dict[str, Any]:
        return {**doc, "group": str(groups[name])} if groups and name in groups else doc

    doc: dict[str, Any] = {
        "inputs": [grouped(n, {"name": n, "live": live} if live else {"name": n, "file": f}) for n, f in inputs],
        "outputs": [grouped(n, {"name": n}) if groups and n in groups else n for n in outputs],
        "sample_rate": rate, "channels": channels, "default_named": default_named,
    }  # fmt: skip
    if communications:
        doc["communications"] = True
    if echo_canceller:
        doc["echo_canceller"] = True
    if input_latency:  # patch 0085: the microphones' buffer range in frames at their rate
        doc["input_latency"] = [max(64, round(input_latency[0] * rate)), min(16384, round(input_latency[1] * rate))]
    if output:
        doc["output"] = {"sample_rate": int(output["sample_rate"]), "channels": int(output["channels"])}
        if output.get("output_latency"):
            doc["output"]["latency"] = float(output["output_latency"])
    return "--lds-audio-devices=" + base64.b64encode(json.dumps(doc, ensure_ascii=False).encode()).decode()


class AudioRing:
    """The live microphone's ring file (Chromium patch 0068 LdsAudioRing, WebKit 0063 read it), little-endian: 0
    "LDSA", 4 u32 version 1, 8 u32 rate, 12 u32 channels, 16 u32 capacity (frames), 20 u32 0, 24 u64 frames written
    (stored after them), 32 the frames, int16. Memory-mapped on both sides: no pipe, socket or server, every OS."""

    HEADER = struct.Struct("<4sIIIIIQ")

    def __init__(self, path: Path, rate: int, channels: int, seconds: int = 2) -> None:
        self.frame = channels * 2
        self.capacity = rate * seconds
        size = self.HEADER.size + self.capacity * self.frame
        with path.open("w+b") as f:
            f.truncate(size)
            self.map = mmap.mmap(f.fileno(), size)  # its own handle: the file may close
        self.HEADER.pack_into(self.map, 0, b"LDSA", 1, rate, channels, self.capacity, 0, 0)
        self.written = 0

    def write(self, data: bytes) -> None:
        frames = len(data) // self.frame
        assert frames <= self.capacity
        at, base = self.written % self.capacity, self.HEADER.size
        head = min(frames, self.capacity - at)
        self.map[base + at * self.frame : base + (at + head) * self.frame] = data[: head * self.frame]
        self.map[base : base + (frames - head) * self.frame] = data[head * self.frame : frames * self.frame]
        self.written += frames
        struct.pack_into("<Q", self.map, 24, self.written)  # after the frames: the reader trusts what it counts

    def close(self) -> None:
        self.map.close()


class VirtualAudio:
    def __init__(self, workdir: Path, media: dict[str, Any]) -> None:
        self.dir = workdir
        self.sock = workdir / "pa.sock"
        self.fifo = workdir / "mic.fifo"
        self.rate = int(media.get("sample_rate", 48000))
        self.channels = int(media.get("channels", 1))
        mic = media.get("microphone_source")
        self.source = AudioSource.model_validate(mic) if mic is not None else None  # None: speakers only
        # What Chromium plays and records at is the server's default spec: real computers have stereo output.
        out = media.get("output") or {}
        self.out_rate = int(out.get("sample_rate", self.rate))
        self.out_channels = int(out.get("channels", 2))
        # patch 0068/0063: the engine reads the microphone from this ring file; no PulseAudio server then
        self.ring_path = Path(str(media["ring"])) if media.get("ring") else None
        self.ring: AudioRing | None = None
        self.mic_label = str(media.get("microphone_label", "Microphone"))
        self.speakers_label = str(media.get("speakers_label", "Speakers"))
        self.buf = bytearray()
        self.fd: int | None = None
        self.pa: asyncio.subprocess.Process | None = None
        self.ffmpeg_proc: asyncio.subprocess.Process | None = None
        self.tasks: list[asyncio.Task[None]] = []
        self.stats: dict[str, Any] = {"state": "starting", "fed_s": 0.0, "silence_s": 0.0, "restarts": 0}
        self.last_data = 0.0  # loop time of the last chunk from the source

    def snapshot(self) -> dict[str, Any]:
        state = self.stats["state"]
        if state == "playing" and asyncio.get_running_loop().time() - self.last_data > 1.0:
            state = "reconnecting"  # ffmpeg is still retrying the source, nothing arrives
        return {
            **self.stats,
            "state": state,
            "fed_s": round(self.stats["fed_s"], 1),
            "buffered_s": round(len(self.buf) / (self.rate * self.channels * 2), 2),
            "silence_s": round(self.stats["silence_s"], 1),
            "microphone": self.mic_label if self.source else None,
            "speakers": self.speakers_label,
            "source": self.source.kind if self.source else None,
            "output": {"sample_rate": self.out_rate, "channels": self.out_channels},
        }

    async def start(self) -> dict[str, str]:
        """Start the audio server (none for a ring) and the feeder; returns the environment the engine needs."""
        pulseaudio, ffmpeg = shutil.which("pulseaudio"), ffmpeg_tool()
        if self.ring_path is not None:
            if self.source is None:
                raise ValueError("a ring is a microphone's")
            if not ffmpeg and self.source.kind != "silence":
                raise LdsError("ffmpeg_missing", "ffmpeg is not installed", hint=FFMPEG_HINT)
            self.prepare()
            self.ring = AudioRing(self.ring_path, self.rate, self.channels)
            self._start_feed(ffmpeg)
            return {}
        if not pulseaudio:
            raise LdsError(
                "pulseaudio_missing", "the profile's audio devices need PulseAudio", hint="apt install pulseaudio"
            )
        if not ffmpeg and self.source and self.source.kind != "silence":
            raise LdsError("ffmpeg_missing", "ffmpeg is not installed", hint=FFMPEG_HINT)
        self.pa = await asyncio.create_subprocess_exec(
            *self.argv(pulseaudio), env=self.prepare(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        paths = [self.sock, self.fifo] if self.source else [self.sock]
        for _ in range(100):
            if all(p.exists() for p in paths) or self.pa.returncode is not None:
                break
            await asyncio.sleep(0.05)
        if not all(p.exists() for p in paths):
            log = self.dir / "pulse.log"
            tail = log.read_text("utf-8", "replace")[-400:] if log.exists() else ""
            await self.stop()
            raise LdsError("pulseaudio_failed", f"the profile's audio server did not start: {tail}")
        if self.source is None:
            self.stats["state"] = "speakers"
            return {"PULSE_SERVER": f"unix:{self.sock}"}
        self.fd = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)
        # While nobody records, the server does not drain the pipe: a small pipe means a recording starts with
        # at most ~0.17 s of old sound instead of the default 64 KiB (~0.7 s).
        with contextlib.suppress(OSError, AttributeError):
            fcntl.fcntl(self.fd, fcntl.F_SETPIPE_SZ, 16384)
        self._start_feed(ffmpeg)
        return {"PULSE_SERVER": f"unix:{self.sock}"}

    def _start_feed(self, ffmpeg: str | None) -> None:
        assert self.source is not None
        self.tasks.append(asyncio.create_task(self._feed()))
        if self.source.kind != "silence":
            assert ffmpeg is not None
            self.tasks.append(asyncio.create_task(self._read_source(ffmpeg, self.source)))
        else:
            self.stats["state"] = "silence"

    def prepare(self) -> dict[str, str]:
        """A fresh private directory with the server's config; returns the server's environment (no host audio)."""
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(mode=0o700, parents=True)
        conf = self.dir / "config" / "pulse"
        conf.mkdir(parents=True)
        (conf / "daemon.conf").write_text(self.daemon_conf(), encoding="utf-8")
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.dir),
            "XDG_RUNTIME_DIR": str(self.dir),
            "XDG_CONFIG_HOME": str(self.dir / "config"),
            "PULSE_CONFIG": str(conf / "daemon.conf"),  # PulseAudio ignores XDG_CONFIG_HOME for daemon.conf
        }

    def daemon_conf(self) -> str:
        # Chromium takes its output (and capture) rate and channels from the server default, not from a device.
        return (
            f"default-sample-rate = {self.out_rate}\ndefault-sample-channels = {self.out_channels}\n"
            "avoid-resampling = yes\n"
        )

    def argv(self, pulseaudio: str) -> list[str]:
        props = "\"device.description='{}'\""
        argv = [
            pulseaudio, "-n", "--daemonize=no", "--exit-idle-time=-1", "--use-pid-file=no",
            f"--log-target=file:{self.dir / 'pulse.log'}",
            "-L", f"module-native-protocol-unix socket={self.sock} auth-anonymous=1",
            "-L", f"module-null-sink sink_name=speakers rate={self.out_rate} channels={self.out_channels} "
            f"sink_properties={props.format(self.speakers_label)}",
        ]  # fmt: skip
        if self.source:  # the microphone keeps its own format; PulseAudio converts for the capture stream
            argv += ["-L", f"module-pipe-source source_name=mic file={self.fifo} format=s16le rate={self.rate} "
                     f"channels={self.channels} source_properties={props.format(self.mic_label)}"]  # fmt: skip
        return argv

    async def _feed(self) -> None:
        chunk = self.rate * self.channels * 2 * 20 // 1000
        silence = bytes(chunk)
        loop = asyncio.get_running_loop()
        due = loop.time()
        while True:
            if len(self.buf) >= chunk:
                data = bytes(self.buf[:chunk])
                del self.buf[:chunk]
                self.stats["fed_s"] += _TICK
            else:
                data = silence
                self.stats["silence_s"] += _TICK
            if self.ring is not None:  # overwritten while nobody records, as a live microphone's sound
                self.ring.write(data)
            elif self.fd is not None:
                with contextlib.suppress(BlockingIOError):  # nobody records: dropped, as with a live microphone
                    os.write(self.fd, data)
            due += _TICK
            delay = due - loop.time()
            if delay < -0.5:  # fell behind (the host was suspended): do not catch up in a burst
                due = loop.time()
            await asyncio.sleep(max(0.0, delay))

    async def _read_source(self, ffmpeg: str, source: AudioSource) -> None:
        ahead = self.rate * self.channels * 2  # one second of audio
        backoff = 1.0
        while True:
            argv = [
                ffmpeg, "-nostdin", "-loglevel", "error", *source_input_args(source, self.rate),
                "-vn", "-f", "s16le", "-ar", str(self.rate), "-ac", str(self.channels), "pipe:1",
            ]  # fmt: skip
            logf = (self.dir / "ffmpeg.log").open("ab")
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=logf
                )
            finally:
                logf.close()
            self.ffmpeg_proc = proc
            assert proc.stdout is not None
            got = False
            while chunk := await proc.stdout.read(16384):
                if not got:
                    got, backoff = True, 1.0
                    self.stats["state"] = "playing"
                while len(self.buf) > ahead:  # back-pressure: decode no further ahead than a second
                    await asyncio.sleep(0.05)
                self.buf += chunk
                self.last_data = asyncio.get_running_loop().time()
            await proc.wait()
            if source.kind == "file" and not source.loop:
                self.stats["state"] = "ended"
                return
            self.stats["restarts"] += 1
            self.stats["state"] = "reconnecting"
            log_text = (
                (self.dir / "ffmpeg.log").read_text("utf-8", "replace") if (self.dir / "ffmpeg.log").exists() else ""
            )
            self.stats["last_error"] = log_text.strip().splitlines()[-1][:200] if log_text.strip() else None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10.0)

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for proc in (self.ffmpeg_proc, self.pa):
            if proc is not None and proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.ring is not None:
            self.ring.close()
            self.ring = None
        shutil.rmtree(self.dir, ignore_errors=True)
