"""WebAudio of the device class (patch 0034, --lds-audio-arch, feature audio_arch) with the device OS's libm (patches
0032 and 0035, --lds-libm=bionic, features libm_bionic and libm_bionic_math), and the device's AudioContext.baseLatency
(the stock --audio-buffer-size), in the LDS Chromium build.

- arm64 + bionic: the capture page's offline graph (two oscillators, a frequency ramp, a biquad, a compressor and a
  convolver: Blink's NEON branches, RustFFT's NEON planner, bionic's exp, powf, log10f, exp2 and log2f) renders the
  very samples a Pixel 9a renders in Chrome 157: the SHA-256 Device Lab captured on it (two captures, the
  same value). Without the switches the samples are this host's x86 code paths and glibc's.
- x64-avx and x64-sse41: vector_math's AVX against SSE kernels and RustFFT's AVX against SSE4.1 planner; x64-avx is
  this host's own code paths on an AVX host.
- baseLatency: max(frames, 128) / sampleRate with Chromium's PulseAudio output; 240 frames at 48 kHz is the Pixel 9a's
  0.005.
- arm64-apple (patch 0056, tested on Linux and macOS): arm64's paths with the Mac's Biquad, a filter without
  automation recursing in double precision as vDSP_deq22D (against a model here, bit for bit), and with --lds-libm=cr
  CORE-MATH's float functions for Apple's libm (their values: lds/p_libm_unittest.cc). The capture page's graph
  is then no longer the Pixel 9a's. Its convolver's vDSP sums (vDSP_conv, vDSP_zvmul, vDSP_svesq) are the Mac's with
  patch 0116 (audio_vdsp_apple): the graph without its compressor renders Chrome 158 on an Apple Silicon Mac's samples.
  The compressor's decibels run Apple's exp10f and log10f, not correctly rounded for 2043672 and 511 floats: macOS's
  values with patch 0118 (libm_apple), and the whole graph is a MacBook Air M4's (7a793409...).

The model's equality with AArch64 for every intrinsic: native/chromium/tests (qemu-aarch64). Needs a build installed
by native/chromium/build.sh (LDS_NATIVE_CHROME selects it); the baseLatency test needs pulseaudio.
"""

import math
import shutil
import struct

import pytest

from tests.integration.test_native_switches import FEATURES, evaluate, needs, port  # noqa: F401 (fixture)

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

# Device Lab, Pixel 9a (GrapheneOS, Android 17), Chrome 157.0.8103.46: audio.offline_render_hash of collector 1.0.0
PIXEL_9A = "d784a99ef161fcadb4f60739c1e8ac187c899b078fc097ac3904efbe7e0bddfe"
# The capture page's offline graph and hash (capture/src/core/collect/audio.ts: buildGraph, hashBuffer) and
# the common fingerprinting compressor recipe (compressorSum).
GRAPH = r"""(async () => {
  const ctx = new OfflineAudioContext(2, 44100, 44100);
  const a = ctx.createOscillator(); a.type = 'triangle';
  a.frequency.setValueAtTime(440, 0); a.frequency.linearRampToValueAtTime(880, 1);
  const b = ctx.createOscillator(); b.type = 'sawtooth'; b.frequency.value = 1000;
  const gain = ctx.createGain(); gain.gain.value = 0.4;
  const filter = ctx.createBiquadFilter(); filter.type = 'lowpass'; filter.frequency.value = 2000; filter.Q.value = 4;
  const comp = ctx.createDynamicsCompressor(); comp.threshold.value = -30; comp.ratio.value = 8;
  const conv = ctx.createConvolver();
  const ir = ctx.createBuffer(2, Math.floor(ctx.sampleRate * 0.25), ctx.sampleRate);
  let x = 0x2545f491;
  for (let c = 0; c < 2; c++) {
    const d = ir.getChannelData(c);
    for (let i = 0; i < d.length; i++) {
      x ^= x << 13; x ^= x >>> 17; x ^= x << 5;
      d[i] = ((x >>> 0) / 0x100000000 - 0.5) * Math.exp((-6 * i) / d.length);
    }
  }
  conv.buffer = ir;
  a.connect(gain); b.connect(gain);
  gain.connect(filter).connect(comp).connect(conv).connect(ctx.destination);
  a.start(0); b.start(0);
  const buf = await ctx.startRendering();
  const all = new Float32Array(buf.length * buf.numberOfChannels);
  for (let c = 0; c < buf.numberOfChannels; c++) all.set(buf.getChannelData(c), c * buf.length);
  const h = await crypto.subtle.digest('SHA-256', all);
  const hash = [...new Uint8Array(h)].map((v) => v.toString(16).padStart(2, '0')).join('');
  const off = new OfflineAudioContext(1, 5000, 44100);
  const osc = off.createOscillator(); osc.type = 'triangle'; osc.frequency.value = 10000;
  const k = off.createDynamicsCompressor();
  k.threshold.value = -50; k.knee.value = 40; k.ratio.value = 12; k.attack.value = 0; k.release.value = 0.25;
  osc.connect(k).connect(off.destination); osc.start(0);
  const d = (await off.startRendering()).getChannelData(0);
  let sum = 0; for (let i = 4500; i < d.length; i++) sum += Math.abs(d[i]);
  return {hash, sum};
})()"""
# Noise through a lowpass at a quarter of the rate with Q 0 dB: coefficients without rounding doubt (sin(pi/2) = 1,
# cos(pi/2) = 6.123233995736766e-17 in fdlibm and glibc alike, 10^0 = 1), no automation, so the Mac's vDSP path runs.
BIQUAD = r"""(async () => {
  const sr = 44100, n = 2048;
  const ctx = new OfflineAudioContext(1, n, sr);
  const buf = ctx.createBuffer(1, n, sr);
  const d = buf.getChannelData(0);
  let x = 0x2545f491;
  for (let i = 0; i < n; i++) { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; d[i] = (x >>> 0) / 0x100000000 - 0.5; }
  const src = new AudioBufferSourceNode(ctx, {buffer: buf});
  src.connect(new BiquadFilterNode(ctx, {type: 'lowpass', frequency: sr / 4, Q: 0})).connect(ctx.destination);
  src.start(0);
  return {input: Array.from(d), output: Array.from((await ctx.startRendering()).getChannelData(0))};
})()"""
# A MacBook Air M4 (Chrome 157) and Chrome 158 on Apple Silicon:
# GRAPH's audio.offline_render_hash and the compressor recipe's sum
MACBOOK_AIR_M4 = "7a7934098bf895b4dafafe6a80d0299457ac4d186b91d7a3b6992f068111f0b0"
MACBOOK_AIR_M4_SUM = 124.0434748024636
# Chrome 158 on Apple Silicon (macOS 27.2): GRAPH without its compressor
MAC_NO_COMPRESSOR = "e29be4e4b0d31fcbae2ecb6a9d4a8d5fd3dbfd6337b93339de93e3599efd0359"
GRAPH_NO_COMPRESSOR = GRAPH.replace(".connect(comp)", "")
LATENCY = "(() => { const c = new AudioContext(); const r = [c.baseLatency, c.sampleRate]; c.close(); return r; })()"
ANDROID = ("--lds-audio-arch=arm64", "--lds-libm=bionic")


def f32(v: float) -> float:
    return struct.unpack("f", struct.pack("f", v))[0]


def biquads(xs: list[float]) -> tuple[list[float], list[float]]:
    """BIQUAD's output by Blink's own loop (double arithmetic, each output stored as float, its state too) and by
    vDSP_deq22D as patch 0056 models it (C[n] = A[n]*B0 + A[n-1]*B1 + A[n-2]*B2 - C[n-1]*B3 - C[n-2]*B4 in double,
    left to right, the state double; ProcessFast stores the float of each)."""
    cosw = math.cos(math.pi * 0.5)
    alpha, beta = 0.5, (1 - cosw) / 2  # sin(theta) / (2 * 10^(0/20))
    inv = 1 / (1 + alpha)
    b0, b1, b2, a1, a2 = beta * inv, 2 * beta * inv, beta * inv, -2 * cosw * inv, (1 - alpha) * inv
    own, deq, x1, x2, y1, y2, d1, d2 = [], [], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
    for x in xs:
        y = f32(b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2)
        d = x * b0 + x1 * b1 + x2 * b2 - d1 * a1 - d2 * a2
        own.append(y)
        deq.append(f32(d))
        x2, x1, y2, y1, d2, d1 = x1, x, y1, y, d1, d
    return own, deq


def avx() -> bool:
    from lds.runtime.browser.emulation import AUDIO_CPU, cpu_missing

    return not cpu_missing("x64-avx", AUDIO_CPU)


async def test_arm64_with_bionic_renders_the_pixel_9as_samples(port):  # noqa: F811
    needs("audio_arch")
    needs("libm_bionic_math")
    android = await evaluate(port, GRAPH, *ANDROID)
    assert android["hash"] == PIXEL_9A
    assert await evaluate(port, GRAPH, *ANDROID) == android  # the same every time
    host = await evaluate(port, GRAPH)
    assert host["hash"] != PIXEL_9A and host["sum"] != android["sum"]


async def test_each_part_of_the_class_changes_the_output(port):  # noqa: F811
    """The NEON code paths and bionic's libm each change the compressor recipe's sum (the knee search compares
    decibels, so one last bit of log10f moves it): four sums. The capture page's graph is the Pixel's with both; the
    code paths alone give its samples only where the host's libm rounds as bionic (glibc 2.41 does, 2.39 does not)."""
    needs("audio_arch")
    needs("libm_bionic_math")
    host, android = await evaluate(port, GRAPH), await evaluate(port, GRAPH, *ANDROID)
    neon = await evaluate(port, GRAPH, "--lds-audio-arch=arm64")
    bionic = await evaluate(port, GRAPH, "--lds-libm=bionic")
    assert len({host["sum"], android["sum"], neon["sum"], bionic["sum"]}) == 4
    assert android["hash"] == PIXEL_9A
    assert neon["hash"] != host["hash"] and PIXEL_9A not in (host["hash"], bionic["hash"])


async def test_x86_levels_are_fixed_code_paths(port):  # noqa: F811
    needs("audio_arch")
    if not avx():
        pytest.skip("this host has no AVX and FMA: x64-avx is refused (UNAVAILABLE)")
    host = await evaluate(port, GRAPH)
    assert await evaluate(port, GRAPH, "--lds-audio-arch=x64-avx") == host  # this host's own level
    sse = await evaluate(port, GRAPH, "--lds-audio-arch=x64-sse41")
    assert sse["hash"] != host["hash"]  # SSE kernels and RustFFT's SSE4.1 planner sum in another order


@pytest.mark.skipif(shutil.which("pulseaudio") is None, reason="pulseaudio missing")
async def test_audio_buffer_size_gives_the_devices_base_latency(port, tmp_path):  # noqa: F811
    from lds.media.audio import VirtualAudio

    needs("audio_arch")  # an LDS build; the switch itself is stock Chromium's
    audio = VirtualAudio(tmp_path / "a", {"output": {"sample_rate": 48000, "channels": 2}})
    env = await audio.start()
    try:
        assert await evaluate(port, LATENCY, "--audio-buffer-size=240", env=env) == [0.005, 48000]  # the Pixel 9a's
        assert await evaluate(port, LATENCY, "--audio-buffer-size=256", env=env) == [256 / 48000, 48000]  # a Mac's
        own = await evaluate(port, LATENCY, env=env)
        assert own[1] == 48000 and own[0] >= 512 / 48000  # PulseAudio's own buffer: 512 frames or more
    finally:
        await audio.stop()


async def test_arm64_apple_runs_the_macs_biquad(port):  # noqa: F811
    """A filter without automation: Blink's float-state loop with arm64 (and on this host), the Mac's double-precision
    vDSP_deq22D recursion with arm64-apple; the two differ in the last bits."""
    needs("audio_arch_apple")
    apple = await evaluate(port, BIQUAD, "--lds-audio-arch=arm64-apple")
    arm64 = await evaluate(port, BIQUAD, "--lds-audio-arch=arm64")
    own, deq = biquads(apple["input"])
    assert arm64["output"] == own and apple["output"] == deq and own != deq


async def test_arm64_apple_convolves_as_accelerate(port):  # noqa: F811
    """Patch 0116: the convolver's direct stage (vDSP_conv), its FFT stages' products (vDSP_zvmul) and the impulse
    response's normalization (vDSP_svesq) as Accelerate computes them: the capture page's graph without its compressor
    is Chrome 158 on an Apple Silicon Mac's, bit for bit."""
    needs("audio_vdsp_apple")
    needs("libm_cr")
    assert GRAPH_NO_COMPRESSOR.count(".connect(conv)") == 1 and ".connect(comp)" not in GRAPH_NO_COMPRESSOR
    mac = await evaluate(port, GRAPH_NO_COMPRESSOR, "--lds-audio-arch=arm64-apple", "--lds-libm=cr")
    assert mac["hash"] == MAC_NO_COMPRESSOR


async def test_a_mac_identity_renders_the_macbooks_graph(port):  # noqa: F811
    """Patches 0116 and 0118: with vDSP's sums and macOS's exp10f and log10f (the compressor's decibels) a Mac
    identity on x86-64 renders the capture page's whole graph as a MacBook Air M4 does, bit for bit."""
    needs("audio_vdsp_apple")
    needs("libm_apple")
    mac = await evaluate(port, GRAPH, "--lds-audio-arch=arm64-apple", "--lds-libm=cr")
    assert mac == {"hash": MACBOOK_AIR_M4, "sum": MACBOOK_AIR_M4_SUM}


async def test_arm64_apple_is_no_longer_the_pixels_output(port):  # noqa: F811
    """The capture page's graph has a biquad: arm64-apple renders another hash than the Pixel 9a's, the same every
    time; the compressor recipe has none, so its sum is arm64's with the same libm."""
    needs("audio_arch_apple")
    needs("libm_cr")
    mac_args = ("--lds-audio-arch=arm64-apple", "--lds-libm=cr")
    mac = await evaluate(port, GRAPH, *mac_args)
    assert mac["hash"] != PIXEL_9A and await evaluate(port, GRAPH, *mac_args) == mac
    apple = await evaluate(port, GRAPH, "--lds-audio-arch=arm64-apple")
    neon = await evaluate(port, GRAPH, "--lds-audio-arch=arm64")
    assert apple["sum"] == neon["sum"] and apple["hash"] != neon["hash"]


# A second of a WAV file at 44.1 kHz (a chirp in 16 bits) decoded for a context at 48 kHz: SincResampler's sums
RESAMPLED = r"""(async () => {
  const n = 44100, b = new DataView(new ArrayBuffer(44 + 2 * n)), s = (at, t) => [...t].forEach((c, i) => b.setUint8(at + i, c.charCodeAt(0)))
  s(0, 'RIFF'); b.setUint32(4, 36 + 2 * n, true); s(8, 'WAVEfmt '); b.setUint32(16, 16, true); b.setUint16(20, 1, true)
  b.setUint16(22, 1, true); b.setUint32(24, n, true); b.setUint32(28, 2 * n, true); b.setUint16(32, 2, true)
  b.setUint16(34, 16, true); s(36, 'data'); b.setUint32(40, 2 * n, true)
  for (let i = 0; i < n; i++) b.setInt16(44 + 2 * i, Math.round(20000 * Math.sin(i * i / 9000)), true)
  const sound = await new OfflineAudioContext(1, 1, 48000).decodeAudioData(b.buffer)
  const h = await crypto.subtle.digest('SHA-256', sound.getChannelData(0))
  return {length: sound.length, hash: [...new Uint8Array(h)].map((v) => v.toString(16).padStart(2, '0')).join('')}
})()"""


async def test_an_arm_device_converts_a_sound_in_four_lanes(port):  # noqa: F811
    """Patch 0198: a sound converted between sample rates has the sums of four lanes on an arm64 device and with
    SSE4.1, which differ from the eight lanes with fused operations of an AVX2 host."""
    needs("arm_resampler")
    results = {a: await evaluate(port, RESAMPLED, f"--lds-audio-arch={a}") for a in ("arm64", "arm64-apple", "x64-sse41")}
    assert results["arm64"] == results["arm64-apple"] == results["x64-sse41"]
    wide = await evaluate(port, RESAMPLED, "--lds-audio-arch=x64-avx")
    assert wide["length"] == results["arm64"]["length"] and wide["hash"] != results["arm64"]["hash"]
