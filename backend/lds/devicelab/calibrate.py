"""CPU throttling calibration: the CPU throttling rate (patch 0070, set live) at which this host's
control-set medians come within tolerance of a target device's. Pure: the caller's `measure(rate)` runs the control set
at that rate and returns its medians, so the iteration is testable without a browser."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from statistics import median
from typing import Any, Literal

from lds.core.errors import LdsError
from lds.devicelab.schemas import CONTROL_SET, BenchmarkResult, Calibration

Measure = Callable[[float], Awaitable[dict[str, float]]]
MAX_RATE = 20.0  # BrowserEnvironmentConfig.cpu_throttling_rate le=20
MAX_ITERATIONS = 6


def control_medians(
    benchmarks: list[BenchmarkResult], versions: dict[str, int] | None = None, names: tuple[str, ...] = CONTROL_SET
) -> dict[str, float]:
    """Medians of the control-set benchmarks (or `names`, e.g. GPU_SET) that ran correctly; with `versions`, only
    those of the same version (another version is another workload)."""
    return {
        b.name: b.stats.median
        for b in benchmarks
        if b.name in names
        and b.stats is not None
        and b.stats.median > 0
        and not b.error
        and b.correct is not False
        and b.stability != "failed"
        and (versions is None or versions.get(b.name) == b.version)
    }


def relative_error(measured: dict[str, float], target: dict[str, float]) -> tuple[float, dict[str, Any]]:
    """Median over the common benchmarks of |measured - target| / target, and the per-benchmark numbers."""
    rows = {
        n: {"measured": measured[n], "target": target[n], "error": abs(measured[n] - target[n]) / target[n]}
        for n in sorted(set(measured) & set(target))
    }
    if not rows:
        raise LdsError("no_control_set", "the measurement and the target have no control-set benchmark in common")
    return median(r["error"] for r in rows.values()), rows


async def calibrate(
    measure: Measure,
    target: dict[str, float],
    *,
    tolerance: float,
    host: str,
    target_snapshot_id: str,
) -> Calibration:
    """Rate 1 first: a target that is not slower than this host cannot be reached (LDS cannot accelerate). Then
    rate_{k+1} = clamp(rate_k * median(target_i / measured_i), 1, 20) until the median relative error is within
    tolerance, at most MAX_ITERATIONS throttled runs. Once a rate has measured too slow, a step to it or past it, or
    back to the highest rate measured too fast (a response steeper than the rate: the Windows duty cycle on a hybrid
    CPU, x13 at rate 3), is the geometric midpoint of the two instead, so the rates close in rather than alternate
    between 1 and 3. The result is the best measured rate, with its own error."""
    iterations: list[dict[str, Any]] = []

    async def run(rate: float) -> dict[str, float]:
        measured = await measure(rate)
        err, rows = relative_error(measured, target)
        iterations.append({"rate": rate, "error": err, "benchmarks": rows})
        return measured

    measured = await run(1.0)
    ratio = median(target[n] / measured[n] for n in iterations[0]["benchmarks"])
    if iterations[0]["error"] > tolerance and ratio > 1:
        rate, fast, slow = 1.0, 1.0, None  # the highest rate measured too fast, the lowest measured too slow
        for _ in range(MAX_ITERATIONS):
            step = median(target[n] / measured[n] for n in iterations[-1]["benchmarks"])
            if step > 1:
                fast = max(fast, rate)
            else:
                slow = rate if slow is None else min(slow, rate)
            new = rate * step
            if slow is not None and not fast < new < slow:
                new = (fast * slow) ** 0.5
            new = round(min(max(new, 1.0), MAX_RATE), 2)
            if new == rate:  # clamped at the maximum (or converged): another run measures the same rate
                break
            rate = new
            measured = await run(rate)
            if iterations[-1]["error"] <= tolerance:
                break
    best = min(iterations, key=lambda i: float(i["error"]))
    status: Literal["within_tolerance", "out_of_tolerance", "unsupported"] = (
        "within_tolerance"
        if best["error"] <= tolerance
        else "unsupported"  # the target is as fast as this host or faster: LDS cannot accelerate
        if ratio <= 1
        else "out_of_tolerance"
    )
    return Calibration(
        host=host,
        target_snapshot_id=target_snapshot_id,
        rate=best["rate"],
        error=best["error"],
        tolerance=tolerance,
        status=status,
        iterations=iterations,
        measured_at=datetime.now(UTC),
    )
