"""The reference model of the "profile" noise mode (tests/support/lds_noise_model.py, patch 0007).

The browser is checked against this model byte for byte in tests/integration/test_native_profile_noise.py; these
tests pin the model's own vectors and the properties the noise spec requires (P6-P8, P11).
"""

import hashlib
import math
import random
import struct
import zlib

import pytest

from tests.support import lds_noise_model as M

SEED, SEED2 = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"


def image(w: int, h: int, seed: int, alpha: bool = True) -> bytes:
    """A gradient with noise, a few translucent and transparent pixels: many candidates for both rules."""
    rnd, out = random.Random(seed), bytearray()
    for y in range(h):
        for x in range(w):
            a = 255 if not alpha or rnd.random() < 0.9 else rnd.choice((0, 128))
            out += bytes(
                (
                    (x * 7 + rnd.randrange(9)) & 255,
                    (y * 5 + rnd.randrange(9)) & 255,
                    (x * y + rnd.randrange(9)) & 255,
                    a,
                )
            )
    return bytes(out)


def changed(a: bytes, b: bytes) -> int:
    return sum(x != y for x, y in zip(a, b, strict=True))


def test_vectors():
    assert M.mix(0) == 0xE220A8397B1DCDAF  # SplitMix64's first output from state 0
    assert M.profile_key(SEED) == 0xC0F039D4A8D2F38D
    assert M.pixel_key(SEED) == 0x3654127CFA199403 and M.audio_key(SEED) == 0xE364D47070E96819
    for bad in ("0123", SEED.upper(), SEED[:-1] + "g", ""):
        with pytest.raises(ValueError):
            M.profile_key(bad)
    img = image(32, 16, 1)
    assert hashlib.sha256(M.noise_pixels(img, 32, 16, SEED, "2d")).hexdigest()[:16] == "8c2cadbd94647e29"
    assert hashlib.sha256(M.noise_pixels(img, 32, 16, SEED, "webgl")).hexdigest()[:16] == "2daadbf731a0bc35"


@pytest.mark.parametrize("rule", ["2d", "webgl"])
def test_pixel_change_is_a_bounded_idempotent_projection(rule):
    for n in range(6):
        w, h = 40, 24
        img = image(w, h, n)
        cands = M.candidates(img, w, h, rule)
        for seed in (SEED, SEED2):
            out = M.noise_pixels(img, w, h, seed, rule)
            assert M.noise_pixels(out, w, h, seed, rule) == out  # f(f(x)) = f(x)
            assert M.candidates(out, w, h, rule) == cands  # decisions read only alpha == 255 and value >> 1
            for i in range(w * h):
                p, q = img[4 * i : 4 * i + 4], out[4 * i : 4 * i + 4]
                assert p[3] == q[3]
                if p == q:
                    continue
                assert p[3] == 255 and i in cands
                mask = cands[i][0]
                assert all((a ^ b) in (0, 1) for a, b in zip(p, q, strict=True))  # bit 0 only
                assert all(mask >> c & 1 for c in range(3) if p[c] != q[c])
                assert len({q[c] & 1 for c in range(3) if mask >> c & 1}) == 1  # one bit for every channel set


@pytest.mark.parametrize("rule", ["2d", "webgl"])
def test_uniform_binary_and_flat_content_have_no_candidates(rule):
    w, h = 33, 21
    solid = bytes((200, 100, 50, 255)) * (w * h)
    qr = b"".join(
        bytes((0, 0, 0, 255) if ((x // 4) ^ (y // 4) ^ (x % 3 == 0)) & 1 else (255, 255, 255, 255))
        for y in range(h)
        for x in range(w)
    )
    for img in (solid, qr):
        assert M.candidates(img, w, h, rule) == {}
    # WebGL: a 1-px flat diagonal line on opaque or transparent black; isolated points on transparent black
    for back in (0, 255):
        line = b"".join(
            bytes((255, 128, 0, 255)) if x == y or (not back and x % 8 == 4 and y % 8 == 4) else bytes((0, 0, 0, back))
            for y in range(h)
            for x in range(w)
        )
        assert M.candidates(line, w, h, "webgl") == {}


def test_two_colour_binary_images_have_no_2d_candidates():
    w, h = 32, 32
    for scale in (1, 4):
        rnd = random.Random(scale)
        bits = [[rnd.random() < 0.5 for _ in range(w // scale)] for _ in range(h // scale)]
        img = b"".join(
            bytes((0, 0, 0, 255)) if bits[y // scale][x // scale] else bytes((255, 255, 255, 255))
            for y in range(h)
            for x in range(w)
        )
        assert M.candidates(img, w, h, "2d") == {}


def test_gray_and_constant_channels_stay():
    w, h = 48, 16
    gray = bytearray(
        b"".join(bytes((v, v, v, 255)) for y in range(h) for x in range(w) for v in [(x * 5 + y * 3) % 256])
    )
    gray[4 * (5 * w + 7) : 4 * (5 * w + 7) + 3] = bytes((10, 200, 30))  # a non-gray pixel
    const_g = b"".join(bytes(((x * 9) % 256, 128, (y * 13 + x) % 256, 255)) for y in range(h) for x in range(w))
    for seed in (SEED, SEED2, "00" * 16):
        for rule in ("2d", "webgl"):
            out = M.noise_pixels(bytes(gray), w, h, seed, rule)
            assert all(out[4 * i] == out[4 * i + 1] == out[4 * i + 2] for i in range(w * h) if i != 5 * w + 7)
            assert all(v == 128 for v in M.noise_pixels(const_g, w, h, seed, rule)[1::4])


def flip_x(img: bytes, w: int, h: int) -> bytes:
    return b"".join(img[4 * (y * w + x) : 4 * (y * w + x) + 4] for y in range(h) for x in reversed(range(w)))


def test_mirrors_and_copies_into_a_transparent_surround_agree():
    w, h = 30, 20
    img = image(w, h, 7, alpha=False)
    for seed in (SEED, SEED2):
        out = M.noise_pixels(img, w, h, seed, "2d")
        assert M.noise_pixels(flip_x(img, w, h), w, h, seed, "2d") == flip_x(out, w, h)
        gl = M.noise_pixels(img, w, h, seed, "webgl")
        assert M.noise_pixels(M.flip_rows(img, w, h), w, h, seed, "webgl") == M.flip_rows(gl, w, h)
        for back in (bytes(4), bytes((9, 9, 9, 128))):  # transparent, translucent
            W, H, ox, oy = w + 9, h + 5, 4, 3
            big = bytearray(back * (W * H))
            for y in range(h):
                big[4 * ((oy + y) * W + ox) : 4 * ((oy + y) * W + ox + w)] = img[4 * y * w : 4 * (y + 1) * w]
            res = M.noise_pixels(bytes(big), W, H, seed, "2d")
            assert b"".join(res[4 * ((oy + y) * W + ox) : 4 * ((oy + y) * W + ox + w)] for y in range(h)) == out


def test_seeds_give_different_images():
    w, h = 64, 32
    img = image(w, h, 3, alpha=False)
    cands = {rule: M.candidates(img, w, h, rule) for rule in ("2d", "webgl")}
    for rule, c in cands.items():
        outs = {M.apply(img, c, M.pixel_key(f"{n:032x}"), rule) for n in range(200)}
        assert len(outs) == 200 and img not in outs, rule


def f32(v: float) -> float:
    return struct.unpack("<f", struct.pack("<f", v))[0]


def test_audio_rule():
    rnd = random.Random(5)
    xs = [f32(rnd.uniform(-1, 1)) for _ in range(4000)] + [f32(rnd.uniform(-1e-3, 1e-3)) for _ in range(1000)]
    for seed in (SEED, SEED2):
        ys = M.noise_audio(xs, seed)
        assert M.noise_audio(ys, seed) == ys  # idempotent
        assert M.noise_audio([-x for x in xs], seed) == [-y for y in ys]  # sign kept, not hashed
        assert M.noise_audio([2 * x for x in xs], seed) == [2 * y for y in ys]  # exponent kept, not hashed
        assert all(abs(y - x) < abs(x) * 2**-15 for x, y in zip(xs, ys, strict=True))
        assert len(set(ys)) <= len(set(xs))
        assert sum(x != y for x, y in zip(xs, ys, strict=True)) > 0.98 * len(xs)
        fixed = [0.0, -0.0, 0.5, -0.25, 1.0, math.inf, -math.inf]
        assert M.noise_audio(fixed, seed) == fixed
        assert math.isnan(M.noise_audio([math.nan], seed)[0])
    assert M.noise_audio([0.1, -0.1, 0.2], SEED) == [0.09999929368495941, -0.09999929368495941, 0.19999858736991882]
    assert M.noise_audio(xs, SEED) != M.noise_audio(xs, SEED2)


def test_lsb_mask_recovers_the_device_value():
    """Limitation L1, recorded: masking bit 0 (pixels) gives the device value back for every seed."""
    w, h = 40, 24
    img = image(w, h, 11)
    for seed in (SEED, SEED2):
        assert M.mask_lsb(M.noise_pixels(img, w, h, seed, "2d")) == M.mask_lsb(img)
        assert M.mask_lsb(M.noise_pixels(img, w, h, seed, "2d", translucent=True)) == M.mask_lsb(img)
    assert changed(M.noise_pixels(img, w, h, SEED, "2d"), img) > 0


# ---- profile_noise_v3: the translucent rule and the 16-bit rule ---------------------------------------------------


class Lcg:
    """The generator of lds_unittests (native/chromium patch 0017), so that both pin the same vectors."""

    def __init__(self, s: int) -> None:
        self.s = s

    def next(self) -> int:
        self.s = (self.s * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
        return self.s >> 33


def lcg_image8(w: int, h: int, s: int) -> bytes:
    g, out = Lcg(s), bytearray()
    for y in range(h):
        for x in range(w):
            r, gg, b = (x * 7 + g.next() % 9) & 255, (y * 5 + g.next() % 9) & 255, (x * y + g.next() % 9) & 255
            n = g.next() % 10
            out += bytes((r, gg, b, 255 if n < 7 else (0, 128, 40)[n - 7]))
    return bytes(out)


def lcg_image16(w: int, h: int, s: int) -> list[int]:
    g, out = Lcg(s), []
    for y in range(h):
        for x in range(w):
            r, gg = (x * 1800 + g.next() % 40) & 0xFFFF, (y * 1300 + g.next() % 40) & 0xFFFF
            b = (x * y * 300 + g.next() % 40) & 0xFFFF
            out += [r, gg, b, 65535 if g.next() % 10 < 8 else g.next() % 65535]
    return out


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_vectors_shared_with_lds_unittests():
    w, h = 23, 17
    img = lcg_image8(w, h, 1)
    assert sha(img) == "cbd96846bcba68fbedf110753debfc33b8ba30d93a68b6bb2d06912f9a68aca5"
    want = {
        ("2d", False): "a95ddbf24cc8e249babf3a062407849b3c41900217c1cd78be7e938628b6814f",
        ("webgl", False): "77540f533905de972f8a2574f7868192cb269214b00a6a433b3392a6a5508d34",
        ("2d", True): "82e16a98a0bda5d6537d751182a7fdacd85245bf1a07e7c3a328edb82052a317",
        ("webgl", True): "f0cc7b3ed61411abe968ef29ebef5b15a5a8dd2fc10942dc3d3be632cd9f0673",
    }
    for (rule, translucent), digest in want.items():
        assert sha(M.noise_pixels(img, w, h, SEED, rule, translucent=translucent)) == digest, (rule, translucent)
    v = lcg_image16(w, h, 2)
    assert sha(struct.pack(f"<{len(v)}H", *v)) == "59be33948e962c152923f7c96b19addbabb825f3d72cfe2bba1a13511e7bfe60"
    for rule, digest in (
        ("2d", "1758a0e9991c2d115328569f77a5bb05612eb91d26dacd2b37f162775b13a950"),
        ("webgl", "bc624d7215c51f5cfa757955e924cf364684d263ea64a4a452b36a8a50d5a38e"),
    ):
        out = M.noise_pixels16(v, w, h, SEED, rule)
        assert sha(struct.pack(f"<{len(out)}H", *out)) == digest, rule


def test_absorbed_changes_keep_the_premultiplied_value_with_a_margin():
    for a in range(1, 255):
        for v in range(256):
            t = v ^ 1
            if M.absorbed(v, t, a):
                p = (v * a + 127) // 255
                assert (t * a + 127) // 255 == p and abs(t * a / 255 - p) <= 0.4
    assert M.absorbed(0, 1, 101) and not M.absorbed(0, 1, 102)  # black text: edges up to alpha 101


def text_like(w: int, h: int, seed: int, colour: tuple[int, int, int]) -> bytes:
    """Antialiased strokes on a transparent background: the device's unpremultiplied export of premultiplied
    pixels, so every translucent colour is what unpremultiplying gives."""
    rnd, out = random.Random(seed), bytearray()
    strokes = [(rnd.uniform(0, w), rnd.uniform(0, h), rnd.uniform(1, 3)) for _ in range(6)]
    for y in range(h):
        for x in range(w):
            d = min(math.hypot(x - sx, (y - sy) * 0.3) - r for sx, sy, r in strokes)
            a = max(0, min(255, round(255 * (0.5 - d))))
            premul = [(c * a + 127) // 255 for c in colour]
            out += bytes((*(min(255, (p * 255 + a // 2) // a) if a else 0 for p in premul), a))
    return bytes(out)


def test_translucent_rule_is_a_bounded_idempotent_projection_that_composites_unchanged():
    for n, colour in enumerate(((0, 0, 0), (0, 102, 153), (102, 204, 0), (255, 102, 0))):
        w, h = 48, 20
        img = text_like(w, h, n, colour)
        tc = M.translucent_candidates(img, w, h)
        assert tc
        for seed in (SEED, SEED2):
            out = M.noise_pixels(img, w, h, seed, "2d", translucent=True)
            assert M.noise_pixels(out, w, h, seed, "2d", translucent=True) == out
            assert M.translucent_candidates(out, w, h) == tc  # decisions read only alpha and value >> 1
            assert M.premultiply(out) == M.premultiply(img)  # drawn or composited: the device's
            assert out != img
            for i in range(w * h):
                p, q = img[4 * i : 4 * i + 4], out[4 * i : 4 * i + 4]
                assert p[3] == q[3] and all((a ^ b) in (0, 1) for a, b in zip(p, q, strict=True))
                assert p == q or i in tc
                if p[0] == p[1] == p[2]:
                    assert q[0] == q[1] == q[2]  # gray stays gray


def test_translucent_rule_agrees_on_mirrors_and_in_a_transparent_surround():
    w, h = 40, 18
    img = text_like(w, h, 5, (0, 102, 153))
    out = M.noise_pixels(img, w, h, SEED, "2d", translucent=True)
    assert M.noise_pixels(flip_x(img, w, h), w, h, SEED, "2d", translucent=True) == flip_x(out, w, h)
    W, H, ox, oy = w + 7, h + 6, 3, 4
    big = bytearray(bytes(4) * (W * H))
    for y in range(h):
        big[4 * ((oy + y) * W + ox) : 4 * ((oy + y) * W + ox + w)] = img[4 * y * w : 4 * (y + 1) * w]
    res = M.noise_pixels(bytes(big), W, H, SEED, "2d", translucent=True)
    assert b"".join(res[4 * ((oy + y) * W + ox) : 4 * ((oy + y) * W + ox + w)] for y in range(h)) == out


def test_text_on_a_transparent_background_differs_per_seed():
    """L8 before profile_noise_v3: such content was the device's for every seed; now every seed gives its own."""
    w, h = 60, 16
    img = text_like(w, h, 9, (0, 0, 0))
    assert M.candidates(img, w, h, "2d") == {}
    assert M.noise_pixels(img, w, h, SEED, "2d") == img
    outs = {M.noise_pixels(img, w, h, f"{n:032x}", "2d", translucent=True) for n in range(200)}
    assert len(outs) == 200 and img not in outs


def png16(w: int, h: int, samples: list[int]) -> bytes:
    rows = b"".join(b"\0" + struct.pack(f">{4 * w}H", *samples[4 * w * y : 4 * w * (y + 1)]) for y in range(h))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    ihdr = struct.pack(">IIBBBBB", w, h, 16, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def test_16bit_rule():
    w, h = 23, 17
    v = lcg_image16(w, h, 2)
    assert M.decode_png16(png16(w, h, v)) == (w, h, v)
    for rule in ("2d", "webgl"):
        out = M.noise_pixels16(v, w, h, SEED, rule)
        assert M.noise_pixels16(out, w, h, SEED, rule) == out and out != v
        cands = M.candidates(v, w, h, rule, depth=16)
        for i in range(w * h):
            p, q = v[4 * i : 4 * i + 4], out[4 * i : 4 * i + 4]
            assert p[3] == q[3] and all((a ^ b) in (0, 1) for a, b in zip(p, q, strict=True))
            assert p == q or (p[3] == 65535 and i in cands)


def test_readback_of_any_rect_and_putting_it_back_agree_with_the_export():
    """Noise on getImageData (patch 0059, WebKit 0048): a read of a rect gets the export rules decided from the rect
    with 1 pixel more on every side (clipped to the canvas), which equals that rect of the whole canvas's export; and a
    canvas whose rect was put back from such a read exports (and reads) exactly as before: nothing is noised twice."""
    for n, (w, h) in enumerate(((40, 24), (48, 20))):
        img = image(w, h, n) if n == 0 else text_like(w, h, n, (0, 102, 153))
        for translucent in (False, True):  # WebKitGTK's exports have no translucent rule
            whole = M.noise_pixels(img, w, h, SEED, "2d", translucent=translucent)
            for x, y, cw, ch in ((0, 0, w, h), (7, 5, 13, 9), (0, 3, w, 1), (w - 1, h - 1, 1, 1), (2, 0, 5, h)):
                ax, ay = max(x - 1, 0), max(y - 1, 0)
                aw, ah = min(x + cw + 1, w) - ax, min(y + ch + 1, h) - ay
                area = M.noise_pixels(crop(img, w, ax, ay, aw, ah), aw, ah, SEED, "2d", translucent=translucent)
                read = crop(area, aw, x - ax, y - ay, cw, ch)
                assert read == crop(whole, w, x, y, cw, ch), (n, translucent, x, y)
                put = bytearray(img)
                for j in range(ch):
                    put[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + cw)] = read[4 * j * cw : 4 * (j + 1) * cw]
                assert M.noise_pixels(bytes(put), w, h, SEED, "2d", translucent=translucent) == whole


def crop(rgba: bytes, w: int, x: int, y: int, cw: int, ch: int) -> bytes:
    return b"".join(rgba[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + cw)] for j in range(ch))


# ---- profile_noise_v4: keyed pairs (9e LK6, LK7: no mask of low bits gives the class's values back) ---------------


def test_v4_pairs_are_keyed_cover_most_values_and_start_at_odd_and_even_values():
    for depth, n in ((8, 256), (16, 65536)):
        tables = [M.Pairs(seed, depth) for seed in (SEED, SEED2)]
        for p in tables:
            assert all(p.lo[v] in (v, v - 1) for v in range(n)) and p.lo[0] == 0
            assert all(p.lo[v] <= p.lo[v + 1] for v in range(n - 1))  # monotone: "between" keeps its meaning
            assert all(p.up[v] == (p.lo[v] != v or (v + 1 < n and p.lo[v + 1] == v)) for v in range(n))
            assert 0.78 < sum(p.up) / n < 0.94  # 3 in 4 starts take a second value: 6 in 7 values are paired
            heads = [v for v in range(n - 1) if p.lo[v + 1] == v]
            assert 0.35 < sum(v % 2 for v in heads) / len(heads) < 0.65  # bit 0 (or any higher bit) is no boundary
        assert tables[0].lo != tables[1].lo


@pytest.mark.parametrize("rule", ["2d", "webgl"])
def test_v4_change_is_a_bounded_idempotent_projection_inside_the_pair(rule):
    w, h = 40, 24
    for n in range(4):
        img = image(w, h, n)
        for seed in (SEED, SEED2):
            pairs = M.Pairs(seed)
            cands = M.candidates(img, w, h, rule, pairs=pairs)
            for translucent in (False, True):
                out = M.noise_pixels(img, w, h, seed, rule, translucent=translucent, v4=True)
                assert M.noise_pixels(out, w, h, seed, rule, translucent=translucent, v4=True) == out
                assert out != img
                assert M.candidates(out, w, h, rule, pairs=pairs) == cands  # decisions read alpha and lo only
                for i in range(w * h):
                    p, q = img[4 * i : 4 * i + 4], out[4 * i : 4 * i + 4]
                    assert p[3] == q[3]
                    for a, b in zip(p[:3], q[:3], strict=True):
                        assert abs(a - b) <= 1 and pairs.lo[a] == pairs.lo[b]
                    assert p == q or i in cands or (translucent and 0 < p[3] < 255)


def test_v4_keeps_gray_and_constant_channels_and_agrees_on_mirrors_and_in_a_surround():
    w, h = 48, 16
    gray = b"".join(bytes((v, v, v, 255)) for y in range(h) for x in range(w) for v in [(x * 5 + y * 3) % 256])
    const_g = b"".join(bytes(((x * 9) % 256, 128, (y * 13 + x) % 256, 255)) for y in range(h) for x in range(w))
    for seed in (SEED, SEED2):
        for rule in ("2d", "webgl"):
            out = M.noise_pixels(gray, w, h, seed, rule, v4=True)
            assert all(out[4 * i] == out[4 * i + 1] == out[4 * i + 2] for i in range(w * h))
            assert all(v == 128 for v in M.noise_pixels(const_g, w, h, seed, rule, v4=True)[1::4])
    w, h = 30, 20
    img = image(w, h, 7, alpha=False)
    out = M.noise_pixels(img, w, h, SEED, "2d", v4=True)
    assert M.noise_pixels(flip_x(img, w, h), w, h, SEED, "2d", v4=True) == flip_x(out, w, h)
    W, H, ox, oy = w + 9, h + 5, 4, 3
    big = bytearray(bytes(4) * (W * H))
    for y in range(h):
        big[4 * ((oy + y) * W + ox) : 4 * ((oy + y) * W + ox + w)] = img[4 * y * w : 4 * (y + 1) * w]
    res = M.noise_pixels(bytes(big), W, H, SEED, "2d", v4=True)
    assert crop(res, W, ox, oy, w, h) == out  # where the content is drawn does not matter (no position input)


def test_v4_no_mask_of_low_bits_gives_the_clean_value_back_or_links_two_profiles():
    """9e LK6/LK7: before v4 masking bit 0 gave every seed the clean (class) image back (test L1 above); with keyed
    pairs no mask of 1-4 low bits does, and two profiles' masked exports differ from each other too."""
    w, h = 64, 48
    img = image(w, h, 11)
    for rule in ("2d", "webgl"):
        outs = [M.noise_pixels(img, w, h, s, rule, translucent=True, v4=True) for s in (SEED, SEED2)]
        for bits in (1, 2, 3, 4):
            masked = [M.mask_lsb(o, bits) for o in outs]
            assert all(m != M.mask_lsb(img, bits) for m in masked), (rule, bits)
            assert masked[0] != masked[1], (rule, bits)
        assert M.mask_lsb(M.noise_pixels(img, w, h, SEED, rule)) == M.mask_lsb(img)  # v3 for contrast


def test_v4_readback_of_any_rect_and_putting_it_back_agree_with_the_export():
    w, h = 40, 24
    img = image(w, h, 0)
    whole = M.noise_pixels(img, w, h, SEED, "2d", translucent=True, v4=True)
    for x, y, cw, ch in ((0, 0, w, h), (7, 5, 13, 9), (0, 3, w, 1), (w - 1, h - 1, 1, 1)):
        ax, ay = max(x - 1, 0), max(y - 1, 0)
        aw, ah = min(x + cw + 1, w) - ax, min(y + ch + 1, h) - ay
        area = M.noise_pixels(crop(img, w, ax, ay, aw, ah), aw, ah, SEED, "2d", translucent=True, v4=True)
        read = crop(area, aw, x - ax, y - ay, cw, ch)
        assert read == crop(whole, w, x, y, cw, ch)
        put = bytearray(img)
        for j in range(ch):
            put[4 * ((y + j) * w + x) : 4 * ((y + j) * w + x + cw)] = read[4 * j * cw : 4 * (j + 1) * cw]
        assert M.noise_pixels(bytes(put), w, h, SEED, "2d", translucent=True, v4=True) == whole


def test_v4_translucent_rule_composites_unchanged():
    w, h = 48, 20
    img = text_like(w, h, 1, (0, 102, 153))
    for seed in (SEED, SEED2):
        out = M.noise_pixels(img, w, h, seed, "2d", translucent=True, v4=True)
        assert out != img and M.premultiply(out) == M.premultiply(img)


def test_v4_16bit_rule():
    w, h = 23, 17
    v = lcg_image16(w, h, 2)
    pairs = M.Pairs(SEED, 16)
    for rule in ("2d", "webgl"):
        out = M.noise_pixels16(v, w, h, SEED, rule, v4=True)
        assert M.noise_pixels16(out, w, h, SEED, rule, v4=True) == out and out != v
        assert all(abs(a - b) <= 1 and pairs.lo[a] == pairs.lo[b] for a, b in zip(v, out, strict=True))
        assert any(a >> 1 != b >> 1 for a, b in zip(v, out, strict=True))  # bit 0 is no boundary


def test_v4_audio_rule():
    rnd = random.Random(5)
    xs = [f32(rnd.uniform(-1, 1)) for _ in range(4000)] + [f32(rnd.uniform(-1e-3, 1e-3)) for _ in range(1000)]
    for seed in (SEED, SEED2):
        ys = M.noise_audio(xs, seed, v4=True)
        assert M.noise_audio(ys, seed, v4=True) == ys  # idempotent
        assert M.noise_audio([-x for x in xs], seed, v4=True) == [-y for y in ys]  # sign kept, not hashed
        assert M.noise_audio([2 * x for x in xs], seed, v4=True) == [2 * y for y in ys]  # exponent kept
        assert all(abs(y - x) < abs(x) * 2**-15 for x, y in zip(xs, ys, strict=True))
        assert sum(x != y for x, y in zip(xs, ys, strict=True)) > 0.97 * len(xs)
        fixed = [0.0, -0.0, 0.5, -0.25, 1.0, 0.375, math.inf, -math.inf]  # low 7 mantissa bits 0: kept
        assert M.noise_audio(fixed, seed, v4=True) == fixed
        assert math.isnan(M.noise_audio([math.nan], seed, v4=True)[0])
        for bits in (7, 8, 9, 12):  # no mask of the low mantissa bits gives the clean render back
            assert M.mask_audio(ys, bits) != M.mask_audio(xs, bits), bits
    assert M.mask_audio(M.noise_audio(xs, SEED, v4=True)) != M.mask_audio(M.noise_audio(xs, SEED2, v4=True))
    assert M.mask_audio(M.noise_audio(xs, SEED)) == M.mask_audio(xs)  # v3 for contrast (9e LK6)


def test_v4_vectors_shared_with_lds_unittests():
    """The digests native/chromium patch 0095's lds_unittests pin for the same inputs (LdsNoiseTest.V4Vectors)."""
    w, h = 64, 48
    img = lcg_image8(w, h, 1)
    got: dict[tuple[str, object], str] = {
        (rule, t): sha(M.noise_pixels(img, w, h, SEED, rule, translucent=t, v4=True))
        for rule in ("2d", "webgl")
        for t in (False, True)
    }
    v = lcg_image16(w, h, 2)
    for rule in ("2d", "webgl"):
        out = M.noise_pixels16(v, w, h, SEED, rule, v4=True)
        got[(rule, 16)] = sha(struct.pack(f"<{len(out)}H", *out))
    assert got == V4_VECTORS
    assert M.noise_audio([0.1, -0.1, 0.2], SEED, v4=True) == V4_AUDIO
    runs = M.audio_runs()
    out = M.noise_audio(struct.unpack(f"<{len(runs)}f", struct.pack(f"<{len(runs)}I", *runs)), SEED, v4=True)
    assert sha(struct.pack(f"<{len(out)}f", *out)) == V4_AUDIO_RUNS


V4_VECTORS: dict[tuple[str, object], str] = {
    ("2d", False): "338eb36379aacd628b8100af3e1c90e82fad8301389dbcce478b6f30194d7e09",
    ("2d", True): "2dff7b922006c73fcd3b60b05fbe01dc20efbae1d842d048416e0624aed5b673",
    ("webgl", False): "92f49012c5ebaf77ad5720f45d8005352c090a3b56f80d33fb3fddb863acfa0f",
    ("webgl", True): "f9584e5d5a6533c7cedea8bc775b3625fc890775d5eb32c929d04a8f403eb3f4",
    ("2d", 16): "fddca821b1393b13dea3064d760d6960ece4a68ff1a03f9a873d8596bdde0a83",
    ("webgl", 16): "04ea9bd35b126f653a7553fab40e755d7a32aae8741951d95baecdb0e2d865d1",
}
# noise_audio(audio_runs(), SEED, v4=True), float32 LE: lds_unittests AudioRunsOfEveryInstructionSetAreTheModel
V4_AUDIO_RUNS = "9c61f14b3547d7a1b2c52a534a26c7355ee93d97a4b5ff1e8b2d639ab77c2c6c"
V4_AUDIO = [0.09999921917915344, -0.09999921917915344, 0.19999843835830688]  # 0x3dcccc64, 0xbdcccc64, 0x3e4ccc64
