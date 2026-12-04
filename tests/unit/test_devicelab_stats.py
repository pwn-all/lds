import math

import pytest

from lds.devicelab import stats
from lds.devicelab.schemas import BenchmarkResult


def result(samples, **kw):
    return BenchmarkResult(name="cpu.int_arith", version=1, category="cpu", samples=samples, stability="stable", **kw)


def test_known_vector_one_to_ten():
    s = stats.compute([float(x) for x in range(1, 11)])
    assert (s.n, s.min, s.max, s.median, s.mean) == (10, 1, 10, 5.5, 5.5)
    assert s.p95 == 10  # nearest rank: ceil(0.95 * 10) = 10th value
    assert s.variance == pytest.approx(82.5 / 9)  # sample variance (n - 1)
    assert s.stdev == pytest.approx(math.sqrt(82.5 / 9))
    assert s.cv == pytest.approx(math.sqrt(82.5 / 9) / 5.5)
    assert stats.outliers(list(range(1, 11))) == []  # fences -3.5 .. 14.5


def test_quartiles_interpolate_and_p95_is_nearest_rank():
    xs = sorted(float(x) for x in range(1, 21))
    assert stats.quantile(xs, 0.25) == 5.75  # h = 19 * 0.25 = 4.75
    assert stats.quantile(xs, 0.5) == 10.5
    assert stats.compute(xs).p95 == 19  # ceil(19) -> 19th value
    assert stats.compute([7.0]).variance == 0 and stats.compute([7.0]).p95 == 7


def test_outlier_and_stability_rules():
    spike = [10.0] * 9 + [50.0]
    assert stats.outliers(spike) == [9]
    assert stats.recompute(result(spike))[2] == "unstable"  # cv = sqrt(160)/14 > 0.15
    steady = [100.0, 101.0, 99.0, 100.0, 101.0, 99.0, 100.0, 100.0, 101.0, 99.0]  # fences 97 .. 103
    assert stats.recompute(result(steady))[2] == "stable"
    tight = [10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 11.0, 11.0]  # 2 of 8 outside the fences, but cv 0.045
    assert len(stats.outliers(tight)) == 2 and stats.recompute(result(tight))[2] == "stable"
    spread = [10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 12.0, 12.0]  # 25 % outliers with cv 0.088
    assert len(stats.outliers(spread)) == 2 and stats.recompute(result(spread))[2] == "unstable"
    assert stats.recompute(result(steady, correct=False))[2] == "failed"
    assert stats.recompute(result(steady, error="TypeError"))[2] == "failed"
    assert stats.recompute(result([])) == (None, [], "skipped")


def test_close_is_relative():
    assert stats.close(1000.0, 1000.0005) and not stats.close(1.0, 1.01) and stats.close(0.0, 0.0)
    assert stats.close(0.0, 2.1e-34)  # absolute floor 1e-12, as in stats.ts


def test_same_sums_as_the_capture_page():
    """stats.ts sums left to right; Python's sum() is compensated and differs on constant non-integer samples.
    Expected values are what stats.ts computes (checked with node)."""
    s = stats.compute([0.1] * 10)
    assert (s.mean, s.variance) == (0.09999999999999999, 2.139922160430262e-34)
    assert stats.compute([16.7] * 30).variance == 5.222803234566699e-29
    assert stats.compute([3.2, 1.1, 7.9, 2.2, 2.25, 2.3, 40.1, 0.333, 1e-3, 5]).variance == 145.29371604444444
