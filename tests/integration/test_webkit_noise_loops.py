"""The row loops of LDSNoise.h (native/webkit patch 0006) for every instruction set, against the reference model.

The engine picks its row loops at run time (AVX-512, AVX2 or baseline: ldsNoiseIsa), and each variant takes a different
mix of straight and sparse row paths (`dense`: 16, 4, 2). test_webkit_profile_noise.py checks the engine on this host's
CPU, so one variant only; this builds the header from the patch outside WebKit (clang -O2, as the package), forces each
variant this CPU can run (tests/support/webkit_noise_loops.cpp) and compares it byte for byte with
tests/support/lds_noise_model.py: both rules, RGBA (readPixels) and BGRA (exports) order, the whole bitmap in place and
sub-rectangles into a copy, on bitmaps whose rows have from none to all of their pixels gated (every `dense` threshold
is crossed), and the audio rule; with patch 0081 also a large rect in chunks of rows on 4 threads against one pass.
Needs no WebKitGTK.
"""

import functools
import itertools
import os
import random
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from lds.runtime import webkit
from tests.support import lds_noise_model as M

ROOT = Path(__file__).resolve().parents[2]
SERIES = ROOT / "native/webkit/patches"
NOISE_H = "Source/WebCore/platform/graphics/LDSNoise.h"
HARNESS = ROOT / "tests/support/webkit_noise_loops.cpp"
SEED = "0123456789abcdef0123456789abcdef"
ISAS = {0: ("baseline", 2), 1: ("AVX2", 4), 2: ("AVX-512", 16)}  # ldsNoiseIsa() -> (name, dense)
# the series' rules: 0078's keyed pairs (profile_noise_v4) when the series has them
R = M.Build(f for p in SERIES.glob("*.patch")
            for line in re.findall(r"^LDS-Features: (.*)$", p.read_text(encoding="utf-8"), re.M) for f in line.split())  # fmt: skip


def series_file(path: str) -> list[str]:
    """`path` as the series leaves it: the hunks of every patch that touches it, in order (they apply exactly)."""
    out: list[str] = []
    for patch in sorted(SERIES.glob("*.patch")):
        lines, i, inside, shift = patch.read_text(encoding="utf-8").splitlines(), 0, False, 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
                inside, shift, i = lines[i + 1][4:].split("\t")[0] == f"b/{path}", 0, i + 2
                continue
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@", line) if inside else None
            if not m:
                i += 1
                continue
            start, n_old, n_new = int(m[1]), int(m[2] or 1), int(m[3] or 1)
            old, new, i = [], [], i + 1
            while len(old) < n_old or len(new) < n_new:
                body = lines[i]
                if body[:1] in (" ", "-"):
                    old.append(body[1:])
                if body[:1] in (" ", "+"):
                    new.append(body[1:])
                i += 1
            at = (start - 1 if n_old else start) + shift
            assert out[at : at + n_old] == old, (patch.name, start)
            out[at : at + n_old] = new
            shift += n_new - n_old
    return out


def header() -> str:
    """LDSNoise.h as the series leaves it, without the parts that need WebCore (its export and readback helpers)."""
    text = "\n".join(series_file(NOISE_H)) + "\n"
    for include in ('#include "ImageBuffer.h"\n', '#include "PixelBuffer.h"\n', "#include <wtf/DataLog.h>\n",
                    '#include "ImageUtilities.h"\n', '#include "NativeImage.h"\n', "#include <wtf/NumberOfCores.h>\n",
                    "#include <wtf/ParallelHelperPool.h>\n", "#include <wtf/Threading.h>\n"):  # fmt: skip
        text = text.replace(include, "")
    if "ParallelHelperPool" in text:
        pool = text.find("template<typename Task>\ninline void ldsNoiseInParallel(")
        if pool >= 0:
            text = text[:pool] + text[text.index("\n}\n", pool) + 3 :]
    skia = text.find("#if USE(SKIA)\n")  # the includes: Skia's pixmaps are only for the export helpers
    if skia >= 0 and skia < text.index("namespace WebCore"):
        text = text[:skia] + text[text.index("#endif\n", skia) + len("#endif\n") :]
    audio = text.rindex("\n// Audio", 0, text.index("inline void ldsNoiseAudio("))
    return text[: text.index("// What an export (toDataURL")] + text[audio + 1 :]


@pytest.fixture(scope="module")
def loops(tmp_path_factory) -> Path:
    clang = shutil.which("clang++")
    if not clang:
        pytest.skip("needs clang++ (the compiler WebKitGTK is built with)")
    out = tmp_path_factory.mktemp("lds-noise-loops")
    (out / "LDSNoise.h").write_text(header())
    exe = out / ("loops.exe" if sys.platform == "win32" else "loops")
    cmd = [clang, "-std=c++2b", "-O2", "-DNDEBUG", "-I", str(out), str(HARNESS), "-o", str(exe)]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return exe


def cpu_isa() -> int:
    if sys.platform == "win32":  # IsProcessorFeaturePresent: PF_AVX512F_INSTRUCTIONS_AVAILABLE, PF_AVX2_...
        import ctypes

        present = ctypes.windll.kernel32.IsProcessorFeaturePresent
        return 2 if present(41) else 1 if present(40) else 0
    from lds.runtime.browser import emulation  # /proc/cpuinfo on Linux; none on an arm64 Mac

    flags = emulation.host_cpu_flags()
    return 2 if {"avx512f", "avx512bw", "avx512dq", "avx512vl"} <= set(flags) else 1 if "avx2" in flags else 0


def bitmaps() -> dict[str, tuple[int, int, bytes]]:
    rnd = random.Random(7)
    out = {}
    # row y: the first y/(h-1) of its pixels a gradient (gated under both rules), the rest flat; translucent holes
    w, h = 203, 48
    px = bytearray()
    for y in range(h):
        for x in range(w):
            if x % 29 == 7:
                px += bytes((60, 30, 20, 128))
            elif x < round(w * y / (h - 1)):
                px += bytes((2 * x & 0xFF, 2 * y, 0x40, 255))
            else:
                px += bytes((200, 100, 50, 255))
    out["ramp"] = (w, h, bytes(px))
    # random colours, mostly opaque: many WebGL candidates, few 2D ones
    w, h = 64, 24
    px = bytearray()
    for _ in range(w * h):
        px += bytes((rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), rnd.choice((255,) * 8 + (128, 0))))
    out["random"] = (w, h, bytes(px))
    # edge sizes: one column, one row, one pixel
    for w, h in ((1, 9), (9, 1), (2, 3), (1, 1)):
        out[f"{w}x{h}"] = (w, h, b"".join(bytes((3 * (x + y), 3 * y, 3 * x, 255)) for y in range(h) for x in range(w)))
    return out


BITMAPS = bitmaps()
RECTS = {"ramp": [(17, 150, 5, 33), (0, 203, 20, 47), (200, 203, 0, 48)], "random": [(1, 63, 0, 24), (5, 6, 7, 8)]}


@functools.cache
def model(name: str, rule: str) -> bytes:
    w, h, px = BITMAPS[name]
    return R.noise_pixels(px, w, h, SEED, rule)


def bgra(px: bytes) -> bytes:  # and back: R and B swap
    out = bytearray(px)
    out[0::4], out[2::4] = px[2::4], px[0::4]
    return bytes(out)


def crop(px: bytes, w: int, x0: int, x1: int, y0: int, y1: int) -> bytes:
    return b"".join(px[4 * (y * w + x0) : 4 * (y * w + x1)] for y in range(y0, y1))


def run(loops: Path, isa: int, args: list, data: bytes) -> bytes:
    env = {"LDS_TEST_ISA": str(isa), "LDS_NOISE_KEY": webkit.noise_key(SEED)}
    if sys.platform == "win32":  # a Windows process needs its system root
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    proc = subprocess.run([str(loops), *map(str, args)], input=data, capture_output=True, env=env, check=True)
    assert proc.stderr.decode().split() == ["isa", str(isa), "dense", str(ISAS[isa][1])], proc.stderr
    return proc.stdout


def test_the_bitmaps_cross_every_dense_threshold():
    """Rows with some but fewer than 1 in `dense` gated pixels, and rows with more, for each rule and variant."""
    for rule in M.S:
        fractions = set()
        for w, h, px in BITMAPS.values():
            rows = [0] * h
            for i in M.candidates(px, w, h, rule, pairs=R.pairs(SEED)):
                rows[i // w] += 1
            fractions |= {n / w for n in rows}
        for _, dense in ISAS.values():
            assert any(0 < f < 1 / dense for f in fractions) and any(f >= 1 / dense for f in fractions), (rule, dense)


@pytest.mark.parametrize("isa", ISAS, ids=[name for name, _ in ISAS.values()])
def test_every_variant_equals_the_model(loops, isa):
    if isa > cpu_isa():
        pytest.skip(f"this CPU cannot run the {ISAS[isa][0]} loops")
    changed = 0
    for name, (w, h, px) in BITMAPS.items():
        for rule in M.S:
            want = model(name, rule)
            changed += want != px
            assert run(loops, isa, [rule, "rgba", w, h, 0, w, 0, h], px) == want, (name, rule)
            assert bgra(run(loops, isa, [rule, "bgra", w, h, 0, w, 0, h], bgra(px))) == want, (name, rule)
            for x0, x1, y0, y1 in RECTS.get(name, []):
                got = run(loops, isa, [rule, "bgra", w, h, x0, x1, y0, y1], bgra(px))
                assert bgra(got) == crop(want, w, x0, x1, y0, y1), (name, rule, x0, x1, y0, y1)
    assert changed >= 4  # the rule did change something (both rules on both large bitmaps)
    rnd = random.Random(isa)
    special = [0, 0x80000000, 0x7F800000, 0xFF800000, 0x7FC00000, 1, 0x100]  # zeros, infinities, a NaN, denormals
    random_bits = (rnd.getrandbits(32) for _ in range(4099))  # finite: a NaN's payload does not survive a Python float
    bits = [b & 0xBFFFFFFF if b >> 23 & 0xFF == 0xFF else b for b in random_bits] + special
    samples = struct.pack(f"<{len(bits)}I", *bits)
    want = struct.pack(f"<{len(bits)}f", *R.noise_audio(struct.unpack(f"<{len(bits)}f", samples), SEED))
    got = run(loops, isa, ["audio", len(bits)], samples)
    assert got == want and got != samples
    # one sample in each of v4's 65536 runs, through the vector loops' gathers or lane loads and their tails
    runs = M.audio_runs()
    for n in (len(runs), 1, 7, 9, 15, 17, 31):
        samples = struct.pack(f"<{n}I", *runs[-n:])
        want = struct.pack(f"<{n}f", *R.noise_audio(struct.unpack(f"<{n}f", samples), SEED))
        assert run(loops, isa, ["audio", n], samples) == want, n


def test_chunks_on_threads_equal_one_pass(loops):
    """Patch 0081: a rect of at least 2 x 2^17 pixels goes in chunks of rows on 4 threads (the harness's stand-in for
    WTF's helper pool), each reading the rows next to it from copies taken before any chunk runs: the same bytes as one
    pass, into a separate buffer and in place (where the neighbouring chunk writes the rows it reads), whole or a part."""
    if "ldsNoiseRectRows" not in header():
        pytest.skip("the series has no patch 0081")
    w, h = 720, 520
    rnd = random.Random(81)
    px = bytearray()
    for y in range(h):  # gradient bands (every pixel gated), flat bands, random pixels, translucent ones
        for x in range(w):
            band = (y // 37 + x // 101) % 4
            px += (bytes((x * 7 + y & 0xFF, y * 3 & 0xFF, x + y * y & 0xFF, 255)) if band == 0 else bytes((90, 140, 30, 255))
                   if band == 1 else bytes((rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), 255)) if band == 2
                   else bytes((60, 30, 20, rnd.choice((255, 255, 128)))))  # fmt: skip
    for isa, rule, order in itertools.product(range(cpu_isa() + 1), M.S, ("rgba", "bgra")):  # every variant here
        for x0, x1, y0, y1 in ((0, w, 0, h), (40, 690, 3, 517), (0, w, 100, 520), (1, w - 1, 1, 30)):
            out = run(loops, isa, ["chunks", rule, order, w, h, x0, x1, y0, y1], bytes(px)).split()
            assert out[0] == b"same" and int(out[1]) > 100, (isa, rule, order, x0, x1, y0, y1, out)
    # 1000x1000 splits into 16 row chunks (63/55 rows) across up to 6 threads
    big_w, big_h = 1000, 1000
    big_px = bytes(((x * 7 + y * 13) & 0xFF) if c < 3 else 255 for y in range(big_h) for x in range(big_w) for c in range(4))
    for x0, x1, y0, y1 in ((0, big_w, 0, big_h), (1, big_w - 1, 1, big_h - 1)):
        out = run(loops, cpu_isa(), ["chunks", "webgl", "rgba", big_w, big_h, x0, x1, y0, y1], big_px).split()
        assert out[0] == b"same" and int(out[1]) > 1000, (x0, x1, y0, y1, out)
    # Concurrent callers and repeated back-to-back calls share the atomic WorkerPool cleanly
    for rule in M.S:
        assert run(loops, cpu_isa(), ["concurrent", rule, "rgba", w, h], bytes(px)).strip() == b"same"
    # Thread-local RowScratch reuse across growing, shrinking, and >4096 widths
    for rule, order in itertools.product(M.S, ("rgba", "bgra")):
        assert run(loops, cpu_isa(), ["reuse", rule, order], b"").strip() == b"same"
