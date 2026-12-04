"""Benchmark statistics. capture/src/core/stats.ts uses the same formulas: the server
recomputes what a capture page reports and flags any difference."""

from __future__ import annotations

import math

from lds.devicelab.schemas import (
    UNSTABLE_CV,
    UNSTABLE_OUTLIER_MIN_CV,
    UNSTABLE_OUTLIER_SHARE,
    BenchmarkResult,
    BenchStats,
    Stability,
)


def quantile(xs: list[float], q: float) -> float:
    """Linear interpolation between the closest ranks of sorted `xs` (R type 7, numpy's default)."""
    h = (len(xs) - 1) * q
    lo = math.floor(h)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (h - lo) * (xs[hi] - xs[lo])


def compute(samples: list[float]) -> BenchStats | None:
    """Warm-up runs are already excluded from `samples`. p95 is nearest-rank; variance is the sample variance."""
    if not samples:
        return None
    xs = sorted(samples)
    n = len(xs)
    # Plain left-to-right sums like stats.ts: Python's sum() of floats is compensated and would differ from it.
    total = 0.0
    for x in samples:
        total += x
    mean = total / n
    squares = 0.0
    for x in samples:
        squares += (x - mean) ** 2
    variance = squares / (n - 1) if n > 1 else 0.0
    stdev = math.sqrt(variance)
    return BenchStats(
        n=n,
        median=quantile(xs, 0.5),
        min=xs[0],
        max=xs[-1],
        p95=xs[math.ceil(0.95 * n) - 1],
        mean=mean,
        variance=variance,
        stdev=stdev,
        cv=stdev / mean if mean > 0 else 0.0,
    )


def outliers(samples: list[float]) -> list[int]:
    """Indices outside Tukey's fences [Q1 - 1.5 IQR, Q3 + 1.5 IQR]."""
    if not samples:
        return []
    xs = sorted(samples)
    q1, q3 = quantile(xs, 0.25), quantile(xs, 0.75)
    lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    return [i for i, x in enumerate(samples) if x < lo or x > hi]


def stability(b: BenchmarkResult, stats: BenchStats | None, outlier_idx: list[int]) -> Stability:
    if b.error or b.correct is False:
        return "failed"
    if stats is None:
        return "skipped"
    if stats.cv > UNSTABLE_CV or (
        stats.cv > UNSTABLE_OUTLIER_MIN_CV and len(outlier_idx) / stats.n >= UNSTABLE_OUTLIER_SHARE
    ):
        return "unstable"
    return "stable"


def recompute(b: BenchmarkResult) -> tuple[BenchStats | None, list[int], Stability]:
    stats = compute(b.samples)
    out = outliers(b.samples)
    return stats, out, stability(b, stats, out)


def close(a: float, b: float, rel: float = 1e-6) -> bool:
    return a == b or abs(a - b) <= rel * max(abs(a), abs(b), 1e-12)  # the floor as in stats.ts
