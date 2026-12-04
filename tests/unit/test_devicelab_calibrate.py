import pytest

from lds.core.errors import LdsError
from lds.devicelab.calibrate import MAX_ITERATIONS, MAX_RATE, calibrate, control_medians, relative_error
from lds.devicelab.schemas import BenchmarkResult, BenchStats

HOST = {"cpu.int_arith": 10.0, "cpu.float_arith": 28.0, "cpu.matmul": 31.0, "cpu.sort": 24.0, "runtime.js_objects": 14.0}
# DevTools throttling is not linear and not the same for every workload: slowdown = rate ** k
EXPONENT = {"cpu.int_arith": 0.5, "cpu.float_arith": 0.6, "cpu.matmul": 0.65, "cpu.sort": 0.7, "runtime.js_objects": 0.9}


def model(slowdown):
    calls = []

    async def measure(rate):
        calls.append(rate)
        return {n: HOST[n] * slowdown(n, rate) for n in HOST}

    return measure, calls


def target(factor):
    return {n: v * factor for n, v in HOST.items()}


async def run(measure, tgt, tolerance=0.25):
    return await calibrate(measure, tgt, tolerance=tolerance, host="h/157", target_snapshot_id="t1")


async def test_converges_on_a_non_linear_slowdown():
    measure, calls = model(lambda n, rate: rate ** EXPONENT[n])
    cal = await run(measure, target(4.0))
    assert cal.status == "within_tolerance" and cal.error <= 0.25 and cal.rate > 4  # sub-linear: above the ratio
    assert calls[0] == 1.0 and len(calls) == len(cal.iterations) <= 1 + MAX_ITERATIONS
    assert (cal.host, cal.target_snapshot_id, cal.tolerance) == ("h/157", "t1", 0.25)
    first = cal.iterations[0]
    assert first["rate"] == 1.0 and set(first["benchmarks"]) == set(HOST)
    assert first["benchmarks"]["cpu.sort"] == {"measured": 24.0, "target": 96.0, "error": 0.75}
    # one non-linear curve for all: a tight tolerance is reached too, in more steps
    tight = await run(model(lambda n, rate: rate**0.8)[0], target(4.0), tolerance=0.02)
    assert tight.status == "within_tolerance" and tight.error <= 0.02 and abs(tight.rate - 4 ** (1 / 0.8)) < 0.2
    assert len(tight.iterations) > len(cal.iterations)
    # diverging curves bound the median error: more iterations, then the best honest result
    spread = await run(model(lambda n, rate: rate ** EXPONENT[n])[0], target(4.0), tolerance=0.02)
    assert spread.status == "out_of_tolerance" and 0.02 < spread.error < cal.error


async def test_converges_on_a_slowdown_steeper_than_the_rate():
    """The Windows duty cycle on a hybrid CPU slows the control set x13 at rate 3: the multiplicative step from 3
    falls back to 1 and alternated between 1 and 3; the rates close in between them instead."""
    measure, calls = model(lambda n, rate: rate**2.4)
    cal = await run(measure, target(3.0))
    assert cal.status == "within_tolerance" and abs(cal.rate - 3 ** (1 / 2.4)) < 0.15, cal.iterations
    assert calls[:2] == [1.0, 3.0] and all(1.0 < r < 3.0 for r in calls[2:]), calls


async def test_a_target_faster_than_the_host_cannot_be_reached():
    measure, calls = model(lambda n, rate: rate)
    cal = await run(measure, target(0.5))
    assert cal.status == "unsupported" and cal.rate == 1.0 and calls == [1.0] and cal.error == 1.0


async def test_a_target_like_the_host_needs_no_throttling():
    measure, calls = model(lambda n, rate: rate)
    cal = await run(measure, target(1.1))
    assert cal.status == "within_tolerance" and cal.rate == 1.0 and calls == [1.0]


async def test_out_of_tolerance_reports_the_best_rate_and_its_real_error():
    measure, calls = model(lambda n, rate: min(rate, 3.0))  # throttling stops working above 3x
    cal = await run(measure, target(10.0))
    assert cal.status == "out_of_tolerance" and abs(cal.error - 0.7) < 1e-9
    assert calls == [1.0, 10.0, MAX_RATE]  # clamped at 20; another run at 20 would measure the same
    assert cal.rate == 10.0  # the first of the equally good rates


async def test_at_most_six_throttled_runs():
    state = {"n": 0}

    async def noisy(rate):  # alternates between too slow and too fast: never within 1 %
        state["n"] += 1
        return {n: v * rate * (1.5 if state["n"] % 2 else 0.6) for n, v in HOST.items()}

    cal = await run(noisy, target(3.0), tolerance=0.01)
    assert cal.status == "out_of_tolerance" and len(cal.iterations) == 1 + MAX_ITERATIONS
    assert cal.error == min(i["error"] for i in cal.iterations)
    assert all(1.0 <= i["rate"] <= MAX_RATE for i in cal.iterations)


def bench(name, median, version=1, correct=True, stability="stable"):
    st = BenchStats(n=1, median=median, min=median, max=median, p95=median, mean=median, variance=0, stdev=0, cv=0)
    return BenchmarkResult(name=name, version=version, category=name.split(".")[0], stats=st, correct=correct,
                           stability=stability, samples=[median])


def test_only_correct_control_set_benchmarks_of_the_same_version_count():
    found = control_medians([bench("cpu.sort", 5), bench("cpu.matmul", 6, correct=False),
                             bench("cpu.int_arith", 7, stability="failed"), bench("gpu.webgl_fill", 8),
                             bench("runtime.js_objects", 9, version=2)], versions={"cpu.sort": 1,
                                                                                   "runtime.js_objects": 1})
    assert found == {"cpu.sort": 5}
    with pytest.raises(LdsError) as e:
        relative_error({"cpu.sort": 1.0}, {"cpu.matmul": 1.0})
    assert e.value.code == "no_control_set"
