"""native/hvgl/lds_hvgl.h: Apple's hvgl/hvpm outlines by the rules CoreText applies, on synthetic tables.

Each test builds a font with the parts it needs, runs native/hvgl/hvgl_dump.cc and checks the outline against the
rule written out here.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HVGL = ROOT / "native" / "hvgl"
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")


@pytest.fixture(scope="module")
def dump(tmp_path_factory) -> Path:
    if not CXX:
        pytest.skip("no C++ compiler")
    exe = tmp_path_factory.mktemp("hvgl") / "hvgl_dump"
    subprocess.run([CXX, "-std=c++17", "-O1", "-Wall", "-Werror", f"-I{HVGL}", str(HVGL / "hvgl_dump.cc"), "-o", str(exe)],
                   check=True)
    return exe


# --- synthetic tables (little-endian, as the manual lays them out) ---

def shape(naxes: int, paths: list[int], blend: list[int], master: list[list[float]],
          deltas: dict[int, list[list[float]]] | None = None) -> tuple:
    return ("S", naxes, paths, blend, master, deltas or {})


def composite(naxes: int, subs: list[tuple[int, int, int]], tree: int, tree_axes: int, *, mastax=(), extax=(), mt=(),
              et=(), mr=(), er=()) -> tuple:
    """subs (part, row offset, axis offset); mastax (row, v); extax (row, col, v); mt (row, x, y); et (row, col, x, y);
    mr (row, angle); er (row, col, angle)."""
    return ("C", naxes, subs, tree, tree_axes, list(mastax), sorted(extax, key=lambda e: (e[1], e[0])), sorted(mt),
            sorted(et), sorted(mr), sorted(er))


def _composite_bytes(c: tuple) -> bytes:
    _, naxes, subs, tree, tree_axes, mastax, extax, mt, et, mr, er = c
    cols = 2 * naxes
    starts = [0] * (cols + 1)
    for _, col, _ in extax:
        starts[col + 1] += 1
    for i in range(cols):
        starts[i + 1] += starts[i]

    def pad4(b: bytes) -> bytes:
        return b + b"\0" * (-len(b) % 4)

    sub_b = b"".join(struct.pack("<IHH", *s) for s in subs)
    idx_b = pad4(struct.pack(f"<{cols + 1}H", *starts) + struct.pack(f"<{len(mastax)}H", *[r for r, _ in mastax])
                 + struct.pack(f"<{len(extax)}H", *[r for r, _, _ in extax]))
    mad_b = struct.pack(f"<{len(mastax)}f", *[v for _, v in mastax])
    ead_b = struct.pack(f"<{len(extax)}f", *[v for _, _, v in extax])
    t_b = pad4(b"".join(struct.pack("<ff", x, y) for _, x, y in mt) + b"".join(struct.pack("<ff", x, y) for _, _, x, y in et)
               + b"".join(struct.pack("<HH", r, col) for r, col, _, _ in et) + struct.pack(f"<{len(mt)}H", *[r for r, _, _ in mt]))
    r_b = pad4(struct.pack(f"<{len(mr)}f", *[v for _, v in mr]) + struct.pack(f"<{len(er)}f", *[v for _, _, v in er])
               + b"".join(struct.pack("<HH", r, col) for r, col, _ in er) + struct.pack(f"<{len(mr)}H", *[r for r, _ in mr]))
    offs, o = [], 36
    for blob in (sub_b, idx_b, mad_b, ead_b, t_b, r_b):
        offs.append(o // 4)
        o += len(blob)
    head = struct.pack("<18H", 1, naxes, len(subs), tree, tree_axes, 2 * naxes, len(mastax), len(extax), len(mt), len(mr),
                       len(et), len(er), *[offs[0], offs[1], offs[2], offs[3], offs[4], offs[5]])
    return head + sub_b + idx_b + mad_b + ead_b + t_b + r_b


def hvgl_table(parts: dict[int, tuple], glyphs: int) -> bytes:
    n = max(max(parts) + 1, glyphs)
    index_at = 24
    base = index_at + 4 * (n + 1)
    data = bytearray()
    offs = []
    for i in range(n):
        data += b"\0" * (-(base + len(data)) % 8)
        offs.append(base + len(data) - index_at)
        p = parts.get(i, shape(0, [], [], []))
        if p[0] == "S":
            _, naxes, paths, blend, master, deltas = p
            nseg = sum(paths)
            blob = bytearray(struct.pack("<HHHH", 0, naxes, len(paths), nseg) + struct.pack(f"<{len(paths)}H", *paths)
                             + bytes(blend))
            blob += b"\0" * (-(base + len(data) + len(blob)) % 8)
            # as many rows as given: a malformed shape may declare more
            blob += struct.pack(f"<{4 * len(master)}d", *[v for seg in master for v in seg])
            for col in range(2 * naxes):
                rows = deltas.get(col, [[0.0] * 4] * nseg)
                blob += struct.pack(f"<{4 * len(rows)}d", *[v for seg in rows for v in seg])
            data += blob
        else:
            data += _composite_bytes(p)
    data += b"\0" * (-(base + len(data)) % 8)
    offs.append(base + len(data) - index_at)
    return struct.pack("<HHIIIII", 3, 1, 0, n, index_at, glyphs, 0) + struct.pack(f"<{n + 1}I", *offs) + bytes(data)


def fvar(axes: list[tuple[bytes, float, float, float]]) -> bytes:
    head = struct.pack(">HHHHHHHH", 1, 0, 16, 2, len(axes), 20, 0, 0)
    return head + b"".join(struct.pack(">4siiiHH", t, round(a * 65536), round(b * 65536), round(c * 65536), 0, 256)
                           for t, a, b, c in axes)


def avar(maps: list[list[tuple[float, float]]]) -> bytes:
    out = struct.pack(">HHHH", 1, 0, 0, len(maps))
    for m in maps:
        out += struct.pack(">H", len(m)) + b"".join(struct.pack(">hh", round(x * 16384), round(y * 16384)) for x, y in m)
    return out


def sfnt(tables: dict[bytes, bytes]) -> bytes:
    tags = sorted(tables)
    off = 12 + 16 * len(tags)
    head = struct.pack(">IHHHH", 0x00010000, len(tags), 0, 0, 0)
    dirs, body = b"", b""
    for tag in tags:
        body += b"\0" * (-(off + len(body)) % 8)
        dirs += struct.pack(">4sIII", tag, 0, off + len(body), len(tables[tag]))
        body += tables[tag]
    return head + dirs + body


ONE_AXIS = fvar([(b"wght", 100, 400, 900)])


def draw(dump: Path, tmp_path: Path, parts: dict[int, tuple], glyph: int, wght: str = "-", *, tables=None) -> list | None:
    font = tmp_path / "t.ttf"
    t = {b"hvgl": hvgl_table(parts, glyph + 1), b"fvar": ONE_AXIS}
    t.update(tables or {})
    font.write_bytes(sfnt(t))
    out = subprocess.run([str(dump), str(font), "0", wght, str(glyph)], capture_output=True, text=True, check=True)
    lines = out.stdout.split("\n")
    if "X" in lines:
        return None
    paths, cur = [], None
    for ln in lines:
        f = ln.split()
        if f and f[0] == "M":
            cur = [tuple(float.fromhex(v) for v in f[1:])]
            paths.append(cur)
        elif f and f[0] == "Q":
            cur.append(tuple(float.fromhex(v) for v in f[1:]))
    return paths


def on_points(path: list) -> list[tuple[float, float]]:
    return [path[0]] + [q[2:] for q in path[1:-1]]


def close(a, b, eps=1e-9) -> bool:
    return all(abs(x - y) <= eps for x, y in zip(a, b, strict=True))


SQUARE = [[0, 0, 0, 0], [100, 0, 100, 0], [100, 100, 100, 100], [0, 100, 0, 100]]


# --- the rules ---

def test_a_path_is_a_closed_run_of_quadratics_through_its_on_curve_points(dump, tmp_path):
    paths = draw(dump, tmp_path, {0: shape(0, [4], [1, 1, 1, 1], SQUARE)}, 0)
    assert paths == [[(0.0, 0.0), (0.0, 0.0, 100.0, 0.0), (100.0, 0.0, 100.0, 100.0), (100.0, 100.0, 0.0, 100.0),
                      (0.0, 100.0, 0.0, 0.0)]]


def test_a_path_of_fewer_than_three_segments_is_not_drawn(dump, tmp_path):
    two = [[0, 0, 0, 0], [100, 0, 100, 0]]
    assert draw(dump, tmp_path, {0: shape(0, [2, 4], [1, 1, 1, 1, 1, 1], two + SQUARE)}, 0) == \
        draw(dump, tmp_path, {0: shape(0, [4], [1, 1, 1, 1], SQUARE)}, 0)


def test_a_negative_axis_value_weighs_the_first_column_by_its_magnitude_and_nothing_is_clamped(dump, tmp_path):
    neg = [[-10, 0, -10, 0]] * 4   # column 0: v < 0
    pos = [[0, 20, 0, 20]] * 4     # column 1: v > 0
    for parent, v in ((-0.25, -0.5), (0.125, 0.25), (0.75, 1.5)):
        # the root composite passes 2 * its wght value to the shape's axis: 1.5 goes beyond the extreme
        parts = {0: composite(1, [(1, 0, 0)], 2, 2, extax=[(0, 0, -2.0), (0, 1, 2.0)]),
                 1: shape(1, [4], [1, 1, 1, 1], SQUARE, {0: neg, 1: pos})}
        wght = 400 + parent * (500 if parent > 0 else 300)
        first = on_points(draw(dump, tmp_path, parts, 0, f"{wght:g}")[0])[0]
        expect = (-10 * -v, 0.0) if v < 0 else (0.0, 20 * v)
        assert close(first, expect), (v, first)


def test_a_curve_point_sits_at_its_clamped_parallel_factor_between_its_handles(dump, tmp_path):
    for t, at in ((0.25, 25.0), (1.3, 100.0), (-0.2, 0.0)):
        segs = [[0, 0, 0, 0], [t, 0, 100, 0], [100, 100, 100, 100]]
        p = draw(dump, tmp_path, {0: shape(0, [3], [1, 0, 1], segs)}, 0)[0]
        assert close(on_points(p)[1], (at, 0.0)), t


def test_a_tangent_point_is_projected_onto_its_handles_line_and_kept_between_them(dump, tmp_path):
    for q, expect in (((40, 30), (40.0, 0.0)), ((130, -5), (100.0, 0.0)), ((-20, 9), (0.0, 0.0))):
        segs = [[0, 0, 0, 0], [q[0], q[1], 100, 0], [100, 100, 100, 100]]
        p = draw(dump, tmp_path, {0: shape(0, [3], [1, 2, 1], segs)}, 0)[0]
        assert close(on_points(p)[1], expect), q


F32_HALF_PI = struct.unpack("<f", struct.pack("<f", math.pi / 2))[0]


def _rot(x, y, a):
    return math.cos(a) * x - math.sin(a) * y, math.sin(a) * x + math.cos(a) * y


def test_a_rotating_column_turns_about_the_point_its_full_transform_keeps_and_columns_run_last_first(dump, tmp_path):
    th, tx, ty, w = 0.5, 30.0, -12.0, 0.625
    # the child's axis 0 carries column 1, a translation; its axis 1 column 3, a rotation with a translation
    parts = {0: composite(1, [(1, 0, 0)], 3, 3, extax=[(0, 1, 1.0), (1, 1, 1.0)]),
             1: composite(2, [(2, 0, 0)], 2, 2, et=[(0, 1, 7.0, 3.0), (0, 3, tx, ty)], er=[(0, 3, th)]),
             2: shape(0, [4], [1, 1, 1, 1], SQUARE)}
    p = on_points(draw(dump, tmp_path, parts, 0, f"{400 + w * 500:g}")[0])
    c, s = math.cos(th), math.sin(th)
    det = (1 - c) ** 2 + s * s
    cx, cy = ((1 - c) * tx - s * ty) / det, (s * tx + (1 - c) * ty) / det
    for (x, y), got in zip([(0, 0), (100, 0), (100, 100), (0, 100)], p, strict=True):
        rx, ry = _rot(x - cx, y - cy, th * w)
        expect = (rx + cx + 7.0 * w, ry + cy + 3.0 * w)   # column 3 first, column 1 after
        assert close(got, expect, 1e-7), (got, expect)


def test_a_master_transform_acts_after_the_extremes_and_an_outer_composite_before_the_inner(dump, tmp_path):
    # root: master translation (5, 0) for the grandchild's row 1; child: master rotation pi/2 and translation (1000, 0)
    # of that row, an extreme translation (0, 50) at wght > default
    parts = {0: composite(1, [(1, 0, 0)], 3, 2, mt=[(1, 5.0, 0.0)], extax=[(0, 1, 1.0)]),
             1: composite(1, [(2, 0, 0)], 2, 1, mt=[(0, 1000.0, 0.0)], mr=[(0, math.pi / 2)], et=[(0, 1, 0.0, 50.0)]),
             2: shape(0, [4], [1, 1, 1, 1], SQUARE)}
    got = on_points(draw(dump, tmp_path, parts, 0, "900")[0])
    for (x, y), g in zip([(0, 0), (100, 0), (100, 100), (0, 100)], got, strict=True):
        x, y = x + 5.0, y               # the root's contribution first
        x, y = x + 0.0, y + 50.0        # then the child's extreme
        x, y = _rot(x, y, F32_HALF_PI)  # its master rotation (a Float32)
        assert close(g, (x + 1000.0, y), 1e-9), (g, (x + 1000.0, y))


def test_axis_values_add_up_over_the_ancestors(dump, tmp_path):
    # the shape's axis: 0.25 from the child's master, 0.5 from the root (its tree row 1) at wght's extreme
    parts = {0: composite(1, [(1, 0, 0)], 3, 2, extax=[(0, 1, 0.5)]),
             1: composite(0, [(2, 0, 0)], 2, 1, mastax=[(0, 0.25)]),
             2: shape(1, [4], [1, 1, 1, 1], SQUARE, {1: [[0, 100, 0, 100]] * 4})}
    assert close(on_points(draw(dump, tmp_path, parts, 0, "900")[0])[0], (0.0, 75.0))


@pytest.mark.parametrize("user, f2dot14", [(400, 0), (100, -16384), (900, 16384), (250, -8192), (650, 8192),
                                           (399.985, 0), (399.96, -2), (650.003, 8192)])
def test_the_font_axis_is_normalized_as_coretext_does(dump, tmp_path, user, f2dot14):
    # the shape's x follows the root's axis 1:1: x = 1000 * normalized
    parts = {0: composite(1, [(1, 0, 0)], 2, 2, extax=[(0, 0, -1.0), (0, 1, 1.0)]),
             1: shape(1, [4], [1, 1, 1, 1], SQUARE, {0: [[-1000, 0, -1000, 0]] * 4, 1: [[1000, 0, 1000, 0]] * 4})}
    x = on_points(draw(dump, tmp_path, parts, 0, f"{user}")[0])[0][0]
    assert x == pytest.approx(1000 * f2dot14 / 16384, abs=1e-9)


def test_avar_takes_the_first_segment_ending_at_or_past_the_value_and_rounds_half_up(dump, tmp_path):
    # PingFang's own form: two points at -1, at 0 and at 1; the default stays 0 (|n| < 1.25e-4)
    av = avar([[(-1, -1), (-1, -0.9919), (-0.5, -0.5), (0, -0.068), (0, 0), (0.5, 0.25), (1, 0.696), (1, 1)]])
    parts = {0: composite(1, [(1, 0, 0)], 2, 2, extax=[(0, 0, -1.0), (0, 1, 1.0)]),
             1: shape(1, [4], [1, 1, 1, 1], SQUARE, {0: [[-16384, 0, -16384, 0]] * 4, 1: [[16384, 0, 16384, 0]] * 4})}

    def f2(user):
        return on_points(draw(dump, tmp_path, parts, 0, f"{user}", tables={b"avar": av})[0])[0][0]
    assert f2(100) == round(-0.9919 * 16384)
    assert f2(400) == 0
    assert f2(900) == round(0.696 * 16384)
    assert f2(250) == round(-0.5 * 16384)
    # 16.16 truncated, then interpolated in double: n = -0.25 -> halfway between -0.5 and -0.068
    y1 = round(-0.068 * 16384) * 4
    assert f2(325) == math.floor((-32768 + 16384 * (y1 + 32768) / 32768) / 4 + 0.5)


def test_hvpm_maps_a_part_to_its_substitute(dump, tmp_path):
    parts = {0: composite(0, [(1, 0, 0)], 2, 0), 1: shape(0, [4], [1, 1, 1, 1], SQUARE),
             2: shape(0, [4], [1, 1, 1, 1], [[v * 2 for v in seg] for seg in SQUARE])}
    hvpm = struct.pack("<HHI", 1, 0, 8) + struct.pack("<I", 1) + struct.pack("<III", 1, 1, 2)
    plain = draw(dump, tmp_path, parts, 0)
    mapped = draw(dump, tmp_path, parts, 0, tables={b"hvpm": hvpm})
    assert on_points(plain[0])[2] == (100.0, 100.0) and on_points(mapped[0])[2] == (200.0, 200.0)


def test_malformed_tables_draw_nothing(dump, tmp_path):
    cycle = {0: composite(0, [(0, 0, 0)], 2, 0)}
    assert draw(dump, tmp_path, cycle, 0) is None
    rows = {0: composite(0, [(1, 0, 0)], 2, 0, mt=[(5, 1.0, 1.0)]), 1: shape(0, [4], [1, 1, 1, 1], SQUARE)}
    assert draw(dump, tmp_path, rows, 0) is None
    short = {0: shape(0, [9], [1] * 9, SQUARE)}
    assert draw(dump, tmp_path, short, 0) is None
