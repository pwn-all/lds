#!/usr/bin/env python3
"""The tables and constants of patch 0118's Apple float exp10, exp2, log10 and log2 (libm/lds_apple_libm.h) that follow
from first principles, computed here.

  apple_libm_tables.py            prints lds_apple_libm_tables.h (patch 0118 carries it)
  apple_libm_tables.py --webkit   prints LDSAppleLibmTables.h (WebKit patch 0090 carries it)

- kExpTable[i]: 2^(i/128) rounded to the nearest double, less i << 45 in its bits (the exponent the kernel adds back).
- kExp10Scale: 128 log2(10) and kLog10Of2: log10(2), each rounded to the nearest double.
- kLog10Table / kLog2Table[i]: {1/c, log_b(c)} for the mantissa's 65 subintervals, c about 1 + i/64. 1/c is the double
  within 2^16 ulps of 1/(1 + i/64) whose log_b(1/c) (less log_b(2) from i = 32 on, where the kernel's exponent is one
  more) lies nearest a double, the classic choice that makes log_b(c) almost exact; the entry's second value is that
  logarithm rounded. Entries 0 and 64 are {1, 0} and {1/2, 0}.
- kPowfLogTable[i] (WebKit 0090, powf): {1/c, 128 log2(c)}, each rounded to the nearest double, c the centre of the
  mantissa's i-th subinterval: 0.703125 + i/256 up to i = 76 (c = 1), then 1 + (i - 76)/128.
- WebKit 0090's kExpScale (128/ln 2), kTwoOverPi, kPiOver2 and kPiOver2Lo (pi/2 less kPiOver2), each rounded.

Pure Python (decimal and integers, 90 digits): about 15 s. tests/unit/test_native_patches.py checks that patch 0118's
file is this output.
"""

from __future__ import annotations

import struct
import sys
from decimal import Decimal, getcontext
from fractions import Fraction

getcontext().prec = 90
LN2 = Decimal(2).ln()
LN10 = Decimal(10).ln()
SHIFT = 220  # fixed-point bits of the log tables' search


def nearest_double(q: Fraction) -> float:
    """q rounded to the nearest double, ties to even (q a normal double's magnitude)."""
    if q == 0:
        return 0.0
    sign, q = (-1, -q) if q < 0 else (1, q)
    e = q.numerator.bit_length() - q.denominator.bit_length()
    if Fraction(2) ** e > q:
        e -= 1
    m = q / Fraction(2) ** (e - 52)
    n, rest = divmod(m.numerator, m.denominator)
    if 2 * rest > m.denominator or (2 * rest == m.denominator and n % 2):
        n += 1
    return sign * float(Fraction(n) * Fraction(2) ** (e - 52))


def bits(d: float) -> int:
    return int.from_bytes(struct.pack("<d", d), "little")


def exp_table() -> list[int]:
    return [bits(nearest_double(Fraction((Decimal(i) / 128 * LN2).exp()))) - (i << 45) for i in range(128)]


def log_table(base: Decimal) -> list[tuple[float, float]]:
    """{1/c, log_base(c)} for i = 0..64 (module doc)."""
    scale = Decimal(2) ** SHIFT
    inv_ln = 1 / base
    rows = [(1.0, 0.0)]
    for i in range(1, 64):
        m0 = int(Fraction(nearest_double(Fraction(64, 64 + i))) * 2**53)  # 1/(1 + i/64) as m0 / 2^53
        # log_b(2^53 / (m0 + j)) less log_b 2 above i = 32: L0 - log_b(1 + j/m0), the series to j^3 (|j/m0| < 2^-36)
        l0 = int(((Decimal(2) ** 53 / m0).ln() - (LN2 if i >= 32 else 0)) * inv_ln * scale)
        a1 = int(scale * inv_ln / m0)
        a2 = int(scale * inv_ln / (2 * Decimal(m0) ** 2))
        a3 = int(scale * inv_ln / (3 * Decimal(m0) ** 3))
        best = None
        for j in range(-(1 << 16), 1 << 16):
            v = l0 - (a1 * j - a2 * j * j + a3 * j * j * j)
            a = abs(v)
            ulp = a.bit_length() - 53  # the nearest double's ulp is 2^ulp in fixed point (|v| < 1)
            r = a & ((1 << ulp) - 1)
            err = min(r, (1 << ulp) - r) << (SHIFT - ulp)  # the distance to it in its ulps, scaled
            if best is None or err < best[0]:
                best = (err, j)
        invc = float(Fraction(m0 + best[1], 2**53))
        exact = ((1 / Decimal(Fraction(invc).numerator) * Fraction(invc).denominator).ln() - (LN2 if i >= 32 else 0))
        rows.append((invc, nearest_double(Fraction(exact * inv_ln))))
    rows.append((0.5, 0.0))
    return rows


def powf_table() -> list[tuple[float, float]]:
    """{1/c, 128 log2(c)} for powf's 128 subintervals (module doc)."""
    rows = []
    for i in range(128):
        c = Fraction(45, 64) + Fraction(i, 256) if i <= 76 else 1 + Fraction(i - 76, 128)
        log2c = Decimal(c.numerator).ln() - Decimal(c.denominator).ln()
        rows.append((nearest_double(1 / c), nearest_double(Fraction(128 * log2c / LN2))))
    return rows


def pi_fraction() -> tuple[int, int]:
    """pi to 90 digits as a fraction (Machin: 16 atan(1/5) - 4 atan(1/239), in integers)."""
    scale = 10**100

    def atan_inv(n: int) -> int:
        total, term, k, sign = 0, scale // n, 1, 1
        while term:
            total += sign * (term // k)
            term //= n * n
            k += 2
            sign = -sign
        return total

    return 16 * atan_inv(5) - 4 * atan_inv(239), scale


def hexf(d: float) -> str:  # C hex float, trailing zeros of the fraction dropped
    h = d.hex()
    sign = "-" if h.startswith("-") else ""
    mant, exp = h.lstrip("-").split("p")
    mant = mant.rstrip("0").rstrip(".")
    return f"{sign}{mant}p{exp}"


def header(webkit: bool = False) -> str:
    exp = exp_table()
    if webkit:
        guard, ns = None, "WebCore::LDSAppleLibm"
        lines = [
            "// Generated by native/chromium/tools/apple_libm_tables.py --webkit: the tables and constants of WebKit"
            " patch",
            "// 0090's Apple float libm (LDSAppleLibm.h), which follow from first principles. Do not edit: run the",
            "// script.",
            "",
            "#pragma once",
            "",
            "#include <array>",
            "#include <cstdint>",
            "",
            f"namespace {ns} {{",
            "",
        ]
    else:
        guard, ns = "THIRD_PARTY_SKIA_SRC_OPTS_LDS_A64_LIBM_LDS_APPLE_LIBM_TABLES_H_", "lds_apple"
        lines = [
            "// Generated by native/chromium/tools/apple_libm_tables.py: the tables and constants of patch 0118's Apple"
            " float",
            "// exp10, exp2, log10 and log2 (lds_apple_libm.h), which follow from first principles. Do not edit: run the",
            "// script.",
            "",
            f"#ifndef {guard}",
            f"#define {guard}",
            "",
            "#include <array>",
            "#include <cstdint>",
            "",
            f"namespace {ns} {{",
            "",
        ]
    lines += [
        "// 2^(i/128) rounded to the nearest double, less i << 45 in its bits, i = 0..127 (exp10f's and exp2f's)",
        "inline constexpr std::array<uint64_t, 128> kExpTable = {",
    ]
    for k in range(0, 128, 3):
        lines.append("    " + " ".join(f"0x{v:016x}ull," for v in exp[k:k + 3]))
    lines += [
        "};",
        f"inline constexpr double kExp10Scale = {hexf(nearest_double(Fraction(128 * LN10 / LN2)))};  // 128 log2(10)",
        f"inline constexpr double kLog10Of2 = {hexf(nearest_double(Fraction(LN2 / LN10)))};  // log10(2)",
        "// {1/c, log10(c)} and {1/c, log2(c)}: the mantissa's 65 subintervals; 1/c the double within 2^16 ulps of",
        "// 1/(1 + i/64) whose logarithm (less log(2) from i = 32 on) lies nearest a double, that logarithm rounded",
    ]
    for name, base in (("kLog10Table", LN10), ("kLog2Table", LN2)):
        lines.append(f"inline constexpr std::array<std::array<double, 2>, 65> {name} = {{{{")
        lines += [f"    {{{hexf(a)}, {hexf(b)}}}," for a, b in log_table(base)]
        lines.append("}};")
    if webkit:
        num, den = pi_fraction()
        half_pi = nearest_double(Fraction(num, 2 * den))
        lines += [
            f"inline constexpr double kExpScale = {hexf(nearest_double(Fraction(128 / LN2)))};  // 128/ln(2)",
            f"inline constexpr double kTwoOverPi = {hexf(nearest_double(Fraction(2 * den, num)))};",
            f"inline constexpr double kPiOver2 = {hexf(half_pi)};",
            f"inline constexpr double kPiOver2Lo = {hexf(nearest_double(Fraction(num, 2 * den) - Fraction(half_pi)))};"
            "  // pi/2 - kPiOver2",
        ]
        lines.append("// {1/c, 128 log2(c)}: powf's 128 subintervals, c their centres (0.703125 + i/256, then"
                     " 1 + (i - 76)/128)")
        lines.append("inline constexpr std::array<std::array<double, 2>, 128> kPowfLogTable = {{")
        lines += [f"    {{{hexf(a)}, {hexf(b)}}}," for a, b in powf_table()]
        lines.append("}};")
        lines += ["", f"}} // namespace {ns}"]
        return "\n".join(lines) + "\n"
    lines += ["", f"}}  // namespace {ns}", "", f"#endif  // {guard}"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(header(webkit="--webkit" in sys.argv[1:]), end="")
