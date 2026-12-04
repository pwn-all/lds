"""Reference model of the LDS "profile" noise mode: native/chromium patch 0007 (lds_noise.h, lds_farbling.h).

Pure Python, bit-exact with the browser:
- an export (toDataURL, toBlob, convertToBlob) of a profile-mode browser, decoded, equals
  ``noise_pixels(<getImageData of the same canvas>, w, h, seed, rule, translucent=True)``: getImageData stays exact,
  so a page gives its own reference; default-framebuffer RGBA8 readPixels and VideoFrame(canvas).copyTo use the
  rules without ``translucent`` (their bytes may be premultiplied); a 16-bit PNG export of a float16 canvas equals
  ``noise_pixels16(<the device export>, ...)``;
- an OfflineAudioContext result equals ``noise_audio(<the same render without a seed>, seed)``.
Builds before the feature profile_noise_v3 (and the WebKitGTK port) have no translucent rule and no 16-bit rule.

Pixels (rule "2d": 2D canvases; "webgl": WebGL canvases and readPixels), on RGBA (8-bit; premultiplied or not: only
opaque pixels count, and only they change):
an opaque pixel p (alpha all ones) whose N4 neighbours all differ from it in colour >> 1 is a candidate when
- 2d: on the left/right or the up/down axis both neighbours are opaque and p lies between them in every channel
  (by value >> 1); channels: those that differ between the neighbours of a passing axis;
- webgl: at least one opaque 8-neighbour and every opaque 8-neighbour differs; channels: those in which some opaque
  8-neighbour differs from p.
Positions outside the bitmap count as non-opaque. A candidate changes when its hash is 0 mod S (2d: 32, webgl: 8);
then bit 0 of each of its channels becomes a hashed bit. Every decision reads only alpha == all ones and value >> 1,
which the change keeps, so the rule is idempotent and can run in place. The 16-bit rule (unpremultiplied
R16G16B16A16, the samples of a 16-bit PNG) is the same with 15-bit codes.

Translucent rule (unpremultiplied 8-bit exports): a pixel with 0 < alpha < 255 whose N4 neighbours all differ from it
in (alpha, colour >> 1) gets a hashed bit in bit 0 of each colour channel v where the result t keeps the premultiplied
value: |t * alpha - 255 * round(v * alpha / 255)| <= 101 (within 0.4 of it, so any premultiplication that rounds
within 0.6 of exact gives the same value). Drawn or composited, such an export is the device's; decoded, it differs.

Audio: a finite, non-zero float32 sample whose low 8 mantissa bits are not all 0 gets those 8 bits from a hash of
its other 15 mantissa bits.

Keyed pairs (feature profile_noise_v4, Chromium patch 0095, WebKit patch 0078; ``v4=True`` here): the rules above read
alpha == all ones and value >> 1 and change bit 0, so masking bit 0 gave every profile of a class the class's own
value back (9e LK6, LK7). With v4 the values of a channel are cut into keyed pairs: from 0 up, each value that starts a
pair takes the next one with it when a hash of the pair key and its position says so (3 in 4; 0 and the top value
always, so black and white change for every key: a mask gives lo at the ends either way), else it stands alone,
so pairs start at odd and even values alike. Every decision reads the lowest value of the pair (lo) instead of
value >> 1 (codes with 8-bit fields, 16-bit ones for 16-bit samples), and a change writes lo + the hashed bit into a
channel whose pair has two values. A change stays within 1 and inside its pair, so the rule is still idempotent, runs
in place and decides alike on every read path; but pairs straddle every power-of-two boundary, so no mask of low bits
gives the clean value back. Audio takes the same kind of pairs over the 65536 runs of 128 values of a sample's
mantissa: a sample whose low 7 mantissa bits are not all 0 becomes the value its block (one run, or two) hashes to,
within 255 units of the mantissa as before.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import struct
import zlib
from collections.abc import Iterable, Sequence

M64 = (1 << 64) - 1
NON_OPAQUE = 0x400000
S = {"2d": 32, "webgl": 8}
TRANSLUCENT_MARGIN = 101


def mix(z: int) -> int:
    """SplitMix64: one step from state z (gamma added, then the finalizer)."""
    z = (z + 0x9E3779B97F4A7C15) & M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


def profile_key(seed: str) -> int:
    """K = U64LE(HMAC-SHA256(seed, "lds-noise/profile/v1")[0:8]) for a seed of 32 lowercase hex characters."""
    if len(seed) != 32 or any(c not in "0123456789abcdef" for c in seed):
        raise ValueError("seed: 32 lowercase hex characters")
    return int.from_bytes(hmac.new(bytes.fromhex(seed), b"lds-noise/profile/v1", hashlib.sha256).digest()[:8], "little")


def pixel_key(seed: str) -> int:
    return mix(profile_key(seed) ^ 0x706978656C730000)


def audio_key(seed: str) -> int:
    return mix(profile_key(seed) ^ 0x617564696F000000)


PAIR_SALT = {8: 8, 16: 16, "audio": 0x61}  # v4's domains: 8-bit channels, 16-bit samples, audio's mantissa runs


def pair_starts(seed: str, salt: int, n: int) -> bytearray:
    """v4: starts[v] = 1 when value v begins its pair (or stands alone), 0 when it is the second value of v - 1's."""
    k = mix(profile_key(seed) ^ 0x7061697273000000) ^ salt << 32  # "pairs"
    starts, u = bytearray(b"\x01" * n), 0
    while u + 1 < n:  # 0 and n - 1 always in a pair of two: black and white change for every key
        if u == 0 or u + 2 == n or (u + 3 != n and (mix(k ^ u) >> 7) & 3):
            starts[u + 1] = 0
            u += 2
        else:
            u += 1
    return starts


class Pairs:
    """v4's pairs of one domain: lo[v], the lowest value of v's pair, and up[v], 1 when the pair has two values."""

    def __init__(self, seed: str, depth: int = 8) -> None:
        n = 1 << depth
        starts = pair_starts(seed, PAIR_SALT[depth], n)
        self.lo = [v if starts[v] else v - 1 for v in range(n)]
        self.up = [int(not starts[v] or (v + 1 < n and not starts[v + 1])) for v in range(n)]

    def write(self, v: int, bit: int) -> int:
        """What a change with `bit` leaves in a channel of value v: lo + bit when its pair has two values."""
        return self.lo[v] + bit if self.up[v] else v


@functools.lru_cache(maxsize=64)
def pairs_of(seed: str, depth: int = 8) -> Pairs:
    """Pairs(seed, depth), made once per seed (a 16-bit table is 65536 hashes)."""
    return Pairs(seed, depth)


def candidates(
    rgba: Sequence[int], w: int, h: int, rule: str, depth: int = 8, pairs: Pairs | None = None
) -> dict[int, tuple[int, int]]:
    """{pixel index: (channel mask, hash input)} for every candidate; mask bit c = channel c of RGB.

    `rgba` holds 4 samples of `depth` (8 or 16) bits per pixel. `pairs` (v4, of that depth): the decisions read each
    value's lo, in `depth`-bit code fields; without, value >> 1 (the input is then seed-independent)."""
    if rule not in S:
        raise ValueError(rule)
    if len(rgba) != 4 * w * h:
        raise ValueError("size")
    top, shift = (1 << depth) - 1, depth if pairs else depth - 1
    non_opaque = 1 << (3 * shift + (0 if pairs else 1))  # 0x400000 for 8 bits; v4: 1 << 24
    lo = pairs.lo if pairs else [v >> 1 for v in range(top + 1)]

    def opaque(x: int, y: int) -> int | None:  # sample offset of an opaque pixel, or None
        if 0 <= x < w and 0 <= y < h and rgba[4 * (y * w + x) + 3] == top:
            return 4 * (y * w + x)
        return None

    def m(i: int) -> tuple[int, int, int]:
        return lo[rgba[i]], lo[rgba[i + 1]], lo[rgba[i + 2]]

    def code(i: int | None) -> int:
        if i is None:
            return non_opaque
        r, g, b = m(i)
        return r | g << shift | b << 2 * shift

    out: dict[int, tuple[int, int]] = {}
    for y in range(h):
        for x in range(w):
            p = opaque(x, y)
            if p is None:
                continue
            mp = m(p)
            n4 = [opaque(x + 1, y), opaque(x - 1, y), opaque(x, y + 1), opaque(x, y - 1)]
            if any(q is not None and m(q) == mp for q in n4):
                continue
            mask = 0
            if rule == "2d":
                passed = False
                for q1, q2 in ((n4[0], n4[1]), (n4[2], n4[3])):
                    if q1 is None or q2 is None:
                        continue
                    a, b = m(q1), m(q2)
                    if all(min(a[c], b[c]) <= mp[c] <= max(a[c], b[c]) for c in range(3)):
                        passed = True
                        mask |= sum(1 << c for c in range(3) if a[c] != b[c])
                if not passed:
                    continue
            else:
                n8 = [
                    q
                    for dy in (-1, 0, 1)
                    for dx in (-1, 0, 1)
                    if (dx or dy) and (q := opaque(x + dx, y + dy)) is not None
                ]
                if not n8 or any(m(q) == mp for q in n8):
                    continue
                for q in n8:
                    mask |= sum(1 << c for c in range(3) if m(q)[c] != mp[c])
            total = sum(mix(code(q) | non_opaque << 1) for q in n4) & M64
            out[p // 4] = (mask, mix(code(p)) ^ total)
    return out


def apply(
    rgba: Sequence[int], cands: dict[int, tuple[int, int]], key_px: int, rule: str, pairs: Pairs | None = None
) -> bytes | list[int]:
    """`rgba` with the candidates that the pixel key selects changed (bytes in, bytes out; a list for 16 bits)."""
    out = list(rgba)
    for i, (mask, hin) in cands.items():
        hh = mix(key_px ^ hin)
        if (hh >> 8) % S[rule]:
            continue
        bit = (hh >> 2) & 1
        for c in range(3):
            if mask >> c & 1:
                v = out[4 * i + c]
                out[4 * i + c] = pairs.write(v, bit) if pairs else (v & ~1) | bit
    return bytes(out) if isinstance(rgba, bytes | bytearray) else out


def translucent_candidates(rgba: bytes, w: int, h: int, pairs: Pairs | None = None) -> dict[int, int]:
    """{pixel index: hash input} for the translucent rule on unpremultiplied 8-bit RGBA (`pairs`: v4's)."""
    if len(rgba) != 4 * w * h:
        raise ValueError("size")
    lo, bits = (pairs.lo, 8) if pairs else ([v >> 1 for v in range(256)], 7)
    non_opaque = 1 << 24 if pairs else NON_OPAQUE

    def pixel(x: int, y: int) -> bytes:
        return rgba[4 * (y * w + x) : 4 * (y * w + x) + 4] if 0 <= x < w and 0 <= y < h else bytes(4)

    def key(p: bytes) -> tuple[int, int, int, int]:
        return p[3], lo[p[0]], lo[p[1]], lo[p[2]]

    def colour(p: bytes) -> int:
        return lo[p[0]] | lo[p[1]] << bits | lo[p[2]] << 2 * bits

    def code(p: bytes) -> int:  # the opaque rule's code: neighbours' terms are the same in both rules
        return colour(p) if p[3] == 255 else non_opaque

    out = {}
    for y in range(h):
        for x in range(w):
            p = pixel(x, y)
            if not 0 < p[3] < 255:
                continue
            n4 = [pixel(x + 1, y), pixel(x - 1, y), pixel(x, y + 1), pixel(x, y - 1)]
            if any(key(q) == key(p) for q in n4):
                continue
            own = (1 << 33 | p[3] << 24 if pairs else 1 << 30 | p[3] << 21) | colour(p)
            out[y * w + x] = mix(own) ^ (sum(mix(code(q) | non_opaque << 1) for q in n4) & M64)
    return out


def absorbed(v: int, t: int, a: int) -> bool:
    """Whether colour t, at alpha a, premultiplies to the same value as v, with a margin (see the module text)."""
    return abs(t * a - 255 * ((v * a + 127) // 255)) <= TRANSLUCENT_MARGIN


def apply_translucent(rgba: bytes, tcands: dict[int, int], key_px: int, pairs: Pairs | None = None) -> bytes:
    out = bytearray(rgba)
    for i, hin in tcands.items():
        bit, a = (mix(key_px ^ hin) >> 2) & 1, out[4 * i + 3]
        for c in range(3):
            v = out[4 * i + c]
            t = pairs.write(v, bit) if pairs else (v & 0xFE) | bit
            if absorbed(v, t, a):
                out[4 * i + c] = t
    return bytes(out)


def noise_pixels(
    rgba: bytes, w: int, h: int, seed: str, rule: str = "2d", translucent: bool = False, v4: bool = False
) -> bytes:
    """What a profile-mode export of the w x h RGBA bitmap `rgba` contains (rows top-down or bottom-up);
    `translucent`: an unpremultiplied export of a build with profile_noise_v3 (not readPixels or copyTo); `v4`: a
    build with profile_noise_v4 (keyed pairs)."""
    key, pairs = pixel_key(seed), pairs_of(seed) if v4 else None
    out = apply(rgba, candidates(rgba, w, h, rule, pairs=pairs), key, rule, pairs)
    assert isinstance(out, bytes)
    return apply_translucent(out, translucent_candidates(rgba, w, h, pairs), key, pairs) if translucent else out


def noise_pixels16(values: Sequence[int], w: int, h: int, seed: str, rule: str = "2d", v4: bool = False) -> list[int]:
    """The 16-bit PNG export of a float16 canvas: the rule on its R16G16B16A16 samples (opaque pixels only)."""
    pairs = pairs_of(seed, 16) if v4 else None
    out = apply(values, candidates(values, w, h, rule, depth=16, pairs=pairs), pixel_key(seed), rule, pairs)
    assert isinstance(out, list)
    return out


def audio_targets(seed: str) -> list[int]:
    """v4: for each of the 65536 runs u of 128 mantissa values, the mantissa its samples become minus u << 7: their
    block's (the run's pair of runs, or the run alone) first mantissa plus a hash of the block below its size."""
    key, n = audio_key(seed), 1 << 16
    starts = pair_starts(seed, PAIR_SALT["audio"], n)
    out = []
    for u in range(n):
        s = u if starts[u] else u - 1
        size = 256 if s + 1 < n and not starts[s + 1] else 128
        out.append((s << 7) + (mix(key ^ s) & (size - 1)) - (u << 7))
    return out


def noise_audio(samples: Iterable[float], seed: str, v4: bool = False) -> list[float]:
    """The OfflineAudioContext data of a profile for `samples` (float32 values) rendered without a seed."""
    key = audio_key(seed)
    values = list(samples)
    bits = struct.unpack(f"<{len(values)}I", struct.pack(f"<{len(values)}f", *values))
    targets = audio_targets(seed) if v4 else []
    out = []
    for b in bits:
        if v4:
            if b & 0x7F and (b >> 23) & 0xFF != 0xFF:  # low 7 mantissa bits not all 0 (so not 0), finite
                u = (b & 0x7FFFFF) >> 7
                b = (b & ~0x7FFFFF) | ((u << 7) + targets[u])
        elif b & 0x7FFFFFFF and (b >> 23) & 0xFF != 0xFF and b & 0xFF:
            b = (b & ~0xFF) | (mix(key ^ ((b & 0x7FFFFF) >> 8)) & 0xFF)
        out.append(b)
    return list(struct.unpack(f"<{len(out)}f", struct.pack(f"<{len(out)}I", *out)))


class Build:
    """The rules of one browser build, by its features: profile_noise_v4's keyed pairs, or the rules before them."""

    def __init__(self, features: Iterable[str]) -> None:
        self.v4 = "profile_noise_v4" in set(features)

    def pairs(self, seed: str, depth: int = 8) -> Pairs | None:
        return pairs_of(seed, depth) if self.v4 else None

    def noise_pixels(self, rgba: bytes, w: int, h: int, seed: str, rule: str = "2d", translucent: bool = False) -> bytes:
        return noise_pixels(rgba, w, h, seed, rule, translucent, v4=self.v4)

    def noise_pixels16(self, values: Sequence[int], w: int, h: int, seed: str, rule: str = "2d") -> list[int]:
        return noise_pixels16(values, w, h, seed, rule, v4=self.v4)

    def noise_audio(self, samples: Iterable[float], seed: str) -> list[float]:
        return noise_audio(samples, seed, v4=self.v4)

    def changes(self, before: int, after: int, seed: str) -> bool:
        """Whether a channel's change from `before` to `after` is one the pixel rules make: bit 0 before v4, within
        the value's keyed pair with v4."""
        if not self.v4:
            return (before ^ after) == 1
        p = pairs_of(seed)
        return before != after and p.up[before] == 1 and p.lo[before] == p.lo[after]


def flip_rows(rgba: bytes, w: int, h: int) -> bytes:
    """Rows in reverse order (WebGL readPixels is bottom-up, toDataURL top-down)."""
    stride = 4 * w
    return b"".join(rgba[y * stride : (y + 1) * stride] for y in reversed(range(h)))


def mask_lsb(values: Sequence[int], bits: int = 1) -> bytes:
    """Every byte with its low `bits` cleared and alpha kept: what an adaptive script compares (limitation L1 before
    profile_noise_v4)."""
    keep = 0xFF ^ ((1 << bits) - 1)
    return bytes(v & (0xFF if i % 4 == 3 else keep) for i, v in enumerate(values))


def mask_audio(samples: Iterable[float], bits: int = 8) -> list[int]:
    """The float32 bit patterns with their low `bits` mantissa bits cleared (9e's masked offline render compares
    them with 8)."""
    values = list(samples)
    return [b & ~((1 << bits) - 1) for b in struct.unpack(f"<{len(values)}I", struct.pack(f"<{len(values)}f", *values))]


def audio_runs() -> list[int]:
    """Test samples (the engines' AudioRuns): the bits of one sample in each of v4's 65536 runs of 128 mantissa values,
    exponents 0 (subnormal), 1, 127, 200 and 254, both signs, low 7 bits 0 (kept) in a third of them."""
    return [
        (u >> 3 & 1) << 31 | (0, 1, 127, 200, 254)[u % 5] << 23 | u << 7 | ((u * 37) % 127 + 1 if u % 3 else 0)
        for u in range(1 << 16)
    ]


def premultiply(rgba: bytes) -> bytes:
    """Colours times alpha / 255, rounded: what drawing an unpremultiplied export into a canvas keeps."""
    return bytes(v if i % 4 == 3 else (v * rgba[i | 3] + 127) // 255 for i, v in enumerate(rgba))


def _png(png: str | bytes) -> tuple[int, int, int, int, bytes]:
    raw = png if isinstance(png, bytes) else base64.b64decode(png.split(",", 1)[1])
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, w, h, depth, ctype, interlace = 8, b"", 0, 0, 0, 0, 0
    while pos < len(raw):
        n, kind = struct.unpack(">I4s", raw[pos : pos + 8])
        body, pos = raw[pos + 8 : pos + 8 + n], pos + 12 + n
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
    if depth not in (8, 16) or ctype not in (2, 6) or interlace:
        raise ValueError(f"unsupported PNG: depth {depth}, colour type {ctype}, interlace {interlace}")
    bpp = (4 if ctype == 6 else 3) * depth // 8
    data, stride, out, prev = zlib.decompress(idat), w * bpp, bytearray(), bytearray(w * bpp)
    for y in range(h):
        f, line = data[y * (stride + 1)], bytearray(data[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride):
            a, b, c = line[i - bpp] if i >= bpp else 0, prev[i], prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out += line
        prev = line
    return w, h, depth, ctype, bytes(out)


def decode_png(png: str | bytes) -> tuple[int, int, bytes]:
    """(w, h, RGBA) of an 8-bit, non-interlaced RGB(A) PNG (bytes or a data URL), as Chromium's encoders write it."""
    w, h, depth, ctype, data = _png(png)
    if depth != 8:
        raise ValueError(f"unsupported PNG: depth {depth}")
    if ctype == 6:
        return w, h, data
    return w, h, b"".join(data[i : i + 3] + b"\xff" for i in range(0, len(data), 3))


def decode_png16(png: str | bytes) -> tuple[int, int, list[int]]:
    """(w, h, RGBA samples) of a 16-bit, non-interlaced RGB(A) PNG; RGB gets alpha 65535."""
    w, h, depth, ctype, data = _png(png)
    if depth != 16:
        raise ValueError(f"unsupported PNG: depth {depth}")
    samples = list(struct.unpack(f">{len(data) // 2}H", data))
    if ctype == 6:
        return w, h, samples
    return w, h, [v for i in range(0, len(samples), 3) for v in (*samples[i : i + 3], 65535)]
