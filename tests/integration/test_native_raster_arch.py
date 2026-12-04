"""The device class's CPU raster code paths (patch 0031, --lds-raster-arch, feature raster_arch) and Android's sin/cos
(patch 0032, --lds-libm=bionic, feature libm_bionic) in the LDS Chromium build, against independent models.

- arm64: a canvas drawn on the CPU (willReadFrequently) computes with Skia's NEON code. Lowp multiply rounds each
  product to 8 bits with NEON's exact division by 255 (vrshrq_n_u16(vrsraq_n_u16(v, v, 8), 8)); x86's code paths use
  (v + 255) >> 8, wrong by one for about a quarter of the products. The page reads every 8-bit destination value
  under three source values; the model below predicts each pixel in both modes.
- highp: color-dodge divides through the reciprocal estimate (FRECPE and one FRECPS step on arm64, RCP14 with AVX-512,
  RCPPS with AVX2): the arm64 output differs from this host's, and x64-ml3 from x64-ml4 (on an AVX-512 host).
- bionic: DOMMatrix.rotate() reads gfx::SinCosDegrees, which calls sin() and cos(): the page sees bionic's values (the
  FreeBSD kernels for |x| <= pi/4 ported below, double for double), and glibc's without the switch.

- vendor (patch 0071, --lds-raster-vendor): x64-ml3's color-dodge and the Opus encoder with Intel's or AMD's
  RCPPS/RSQRTPS, Intel's Opus bytes as a real Intel CPU's.

Native unit tests of the same code: lds_unittests (LdsNeonModel, LdsRasterArch, LdsRasterVendor, LdsLibm). The model's equality with
AArch64 for every intrinsic and every raster stage: native/chromium/tests/neon_model (qemu-aarch64). Needs a build
installed by native/chromium/build.sh (LDS_NATIVE_CHROME selects it).
"""

import json
import math
import platform
import struct
import sys
from pathlib import Path

import pytest

from tests.integration.test_native_switches import FEATURES, evaluate, needs, port  # noqa: F401 (fixture)

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

SOURCES = (100, 203, 17)
MULTIPLY = """async (sources) => {
  const out = {};
  for (const s of sources) {
    const c = document.createElement('canvas');
    c.width = 256; c.height = 1;
    const g = c.getContext('2d', {willReadFrequently: true});  // drawn on the CPU
    const dst = new ImageData(256, 1);
    for (let d = 0; d < 256; d++) dst.data.set([d, d, d, 255], 4 * d);
    g.putImageData(dst, 0, 0);
    g.globalCompositeOperation = 'multiply';
    g.fillStyle = `rgb(${s},${s},${s})`;
    g.fillRect(0, 0, 256, 1);
    const px = g.getImageData(0, 0, 256, 1).data;
    out[s] = Array.from({length: 256}, (_, d) => px[4 * d + 1]);
  }
  return out;
}"""
DODGE = """(async () => {
  const c = document.createElement('canvas');
  c.width = 256; c.height = 16;
  const g = c.getContext('2d', {willReadFrequently: true});
  const grad = g.createLinearGradient(0, 0, 256, 0);
  grad.addColorStop(0, '#102030'); grad.addColorStop(1, '#f0e0d0');
  g.fillStyle = grad; g.fillRect(0, 0, 256, 16);
  for (const [mode, y] of [['color-dodge', 0], ['color-burn', 4], ['hue', 8], ['luminosity', 12]]) {
    g.globalCompositeOperation = mode;
    const s = g.createLinearGradient(0, 0, 0, 256);
    s.addColorStop(0, 'rgba(250, 40, 90, 0.8)'); s.addColorStop(1, 'rgba(30, 200, 240, 0.6)');
    g.fillStyle = s; g.fillRect(0, y, 256, 4);
  }
  const px = g.getImageData(0, 0, 256, 16).data;
  let h = 2166136261;  // FNV-1a of the pixels
  for (const v of px) h = Math.imul(h ^ v, 16777619) >>> 0;
  return h;
})()"""
ROTATE = "(degrees) => degrees.map(d => { const m = new DOMMatrix().rotate(d); return [m.m12, m.m11]; })"


def call(fn: str, arg: object) -> str:
    """An expression that calls the page function `fn` with `arg`."""
    return f"({fn})({json.dumps(arg)})"


def neon_div255(v: int) -> int:
    return (v + 128 + ((v + 128) >> 8)) >> 8


def x86_div255(v: int) -> int:
    return (v + 255) >> 8


def multiply(div) -> dict[str, list[int]]:  # page.evaluate turns the object's number keys into strings
    return {str(s): [div(s * d) for d in range(256)] for s in SOURCES}


# FreeBSD msun's __kernel_sin and __kernel_cos (bionic's libm/upstream-freebsd, k_sin.c and k_cos.c) with s_sin.c's and
# s_cos.c's tiny-argument shortcuts: sin and cos for |x| <= pi/4, each operation rounded to double as compiled without
# FP contraction.
S1, S2, S3 = -1.66666666666666324348e-01, 8.33333333332248946124e-03, -1.98412698298579493134e-04
S4, S5, S6 = 2.75573137070700676789e-06, -2.50507602534068634195e-08, 1.58969099521155010221e-10
C1, C2, C3 = 4.16666666666666019037e-02, -1.38888888888741095749e-03, 2.48015872894767294178e-05
C4, C5, C6 = -2.75573143513906633035e-07, 2.08757232129817482790e-09, -1.13596475577881948265e-11


def _high(x: float) -> int:
    return (struct.unpack("<Q", struct.pack("<d", x))[0] >> 32) & 0x7FFFFFFF


def bionic_sin(x: float) -> float:
    assert _high(x) <= 0x3FE921FB
    if _high(x) < 0x3E500000:
        return x
    z = x * x
    w = z * z
    r = S2 + z * (S3 + z * S4) + z * w * (S5 + z * S6)
    v = z * x
    return x + v * (S1 + z * r)


def bionic_cos(x: float) -> float:
    assert _high(x) <= 0x3FE921FB
    if _high(x) < 0x3E46A09E:
        return 1.0
    z = x * x
    w = z * z
    r = z * (C1 + z * (C2 + z * C3)) + w * w * (C4 + z * (C5 + z * C6))
    hz = 0.5 * z
    w = 1.0 - hz
    return w + (((1.0 - w) - hz) + (z * r - x * 0.0))


DEGREES = [round(0.37 * k, 2) for k in range(1, 121)]  # (0, 45): gfx::SinCosDegrees calls sin/cos unreduced


def rotation(sin, cos) -> list[list[float]]:
    return [[sin(d * (math.pi / 180)), cos(d * (math.pi / 180))] for d in DEGREES]  # base::DegToRad


def test_the_models_tell_the_code_paths_apart():
    """Each check below compares two models that disagree on its inputs; glibc here is this test's own libm."""
    assert sum(a != b for s in SOURCES for a, b in zip(multiply(neon_div255)[str(s)], multiply(x86_div255)[str(s)],
                                                        strict=True)) > 100  # fmt: skip
    assert rotation(bionic_sin, bionic_cos) != rotation(math.sin, math.cos)


# an arm64 host (an Apple Silicon Mac): its own code paths are the arm64 class's (mac-0031)
ARM_HOST = platform.machine().lower() in ("arm64", "aarch64")


async def test_arm64_cpu_canvas_computes_as_neon_and_the_host_as_x86(port):  # noqa: F811
    needs("raster_arch")
    assert await evaluate(port, call(MULTIPLY, SOURCES), "--lds-raster-arch=arm64") == multiply(neon_div255)
    assert await evaluate(port, call(MULTIPLY, SOURCES)) == multiply(neon_div255 if ARM_HOST else x86_div255)


async def test_reciprocal_estimates_follow_the_code_paths(port):  # noqa: F811
    needs("raster_arch")
    if ARM_HOST:
        pytest.skip("an arm64 host's own estimates are the arm64 class's; x86's are not built here (mac-0031)")
    host = await evaluate(port, DODGE)
    arm64 = await evaluate(port, DODGE, "--lds-raster-arch=arm64")
    assert arm64 != host and arm64 == await evaluate(port, DODGE, "--lds-raster-arch=arm64")  # its own, every time
    from lds.runtime.browser.emulation import RASTER_CPU, cpu_missing

    if cpu_missing("x64-ml4", RASTER_CPU):
        pytest.skip("this host has no AVX-512: x64-ml4 is refused (UNAVAILABLE), x64-ml3 is its own code path")
    ml3 = await evaluate(port, DODGE, "--lds-raster-arch=x64-ml3")
    assert await evaluate(port, DODGE, "--lds-raster-arch=x64-ml4") == host  # this host's own level
    assert ml3 not in (host, arm64)  # RCPPS, not RCP14 or FRECPE


OPUS = """(async () => {  // WebCodecs Opus of a fixed signal: its pulse search uses RCPPS and RSQRTPS (vq_sse2.c)
  const chunks = [];
  const enc = new AudioEncoder({output: (c) => { const b = new Uint8Array(c.byteLength); c.copyTo(b); chunks.push(b); },
                                error: (e) => { throw e; }});
  enc.configure({codec: 'opus', sampleRate: 48000, numberOfChannels: 1, bitrate: 32000});
  const n = 48000, data = new Float32Array(n);
  for (let i = 0; i < n; i++) data[i] = 0.4 * Math.sin(2 * Math.PI * 440 * i / 48000) +
      0.2 * Math.sin(2 * Math.PI * 1234.5 * i / 48000) * Math.sin(i / 3000);
  for (let off = 0; off < n; off += 960) {
    enc.encode(new AudioData({format: 'f32-planar', sampleRate: 48000, numberOfFrames: 960, numberOfChannels: 1,
                              timestamp: off * 1e6 / 48000, data: data.slice(off, off + 960)}));
  }
  await enc.flush();
  const all = new Uint8Array(chunks.reduce((s, c) => s + c.length, 0));
  let o = 0;
  for (const c of chunks) { all.set(c, o); o += c.length; }
  const d = await crypto.subtle.digest('SHA-256', all);
  return [...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join('').slice(0, 16);
})()"""
# Edge 158.0.4370.33 on an 11th-generation Intel Core (Windows 11): the bytes --lds-raster-vendor=intel gives here
INTEL_OPUS = "2076919c6011fb19"


async def test_a_vendors_reciprocal_estimates_draw_and_encode_as_its_cpus(port):  # noqa: F811
    """Patch 0071: x64-ml3's color-dodge and the Opus encoder compute with Intel's or AMD's RCPPS/RSQRTPS; this host's
    own vendor's model gives its own bits; Intel's Opus is a real Intel CPU's."""
    needs("raster_vendor")
    import platform

    ml3 = "--lds-raster-arch=x64-ml3"
    intel, amd = [await evaluate(port, DODGE, ml3, f"--lds-raster-vendor={v}") for v in ("intel", "amd")]
    assert intel != amd  # the blend divides through the estimate
    assert await evaluate(port, OPUS, "--lds-raster-vendor=intel") == INTEL_OPUS
    cpu = Path("/proc/cpuinfo").read_text() if sys.platform.startswith("linux") else platform.processor()
    x64 = platform.machine().lower() in ("x86_64", "amd64")
    own = "amd" if "AuthenticAMD" in cpu else "intel" if x64 else ""
    if own:
        assert await evaluate(port, DODGE, ml3) == (amd if own == "amd" else intel)
        assert await evaluate(port, OPUS) == await evaluate(port, OPUS, f"--lds-raster-vendor={own}")


async def test_bionic_libm_gives_dommatrix_androids_sin_and_cos(port):  # noqa: F811
    needs("libm_bionic")
    from lds.runtime.browser.emulation import LIBM_CPU, cpu_missing

    if cpu_missing("bionic", LIBM_CPU):
        pytest.skip("this host has no FMA: --lds-libm=bionic is refused")
    assert await evaluate(port, call(ROTATE, DEGREES), "--lds-libm=bionic") == rotation(bionic_sin, bionic_cos)
    assert await evaluate(port, call(ROTATE, DEGREES)) == rotation(math.sin, math.cos)  # glibc's, as this process's
