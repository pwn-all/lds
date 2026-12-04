"""WebKit CPU throttling by an OS quota (lds.platform.cpu_quota): on Linux cgroup v2 cpu.max on a child of the cgroup
systemd delegates to LDS (lds.platform.linux.cgroup), joined by the WebKit runner before WebKit starts, so its
WebKitWebProcess and WebKitNetworkProcess run in it too; on Windows a duty cycle of the runner's job object.
Calibrated like Chromium's rate (lds.devicelab.calibrate) on the capture page's control set.

Runs as lds inside a transient scope root creates with delegation (docs/DEVELOPMENT.md), e.g.
    sudo systemd-run --scope -p User=lds --uid=lds --gid=lds -p Delegate=yes -- <venv>/bin/python -m pytest ...
Without a delegated cgroup the quota tests skip with that reason; the UNSUPPORTED path is tested anywhere.
"""

import asyncio
import threading
import time
from pathlib import Path
from statistics import median

import pytest

from lds.devicelab import engines
from lds.devicelab.calibrate import calibrate
from lds.diagnostics.browser import CAPTURE_PAGE
from lds.platform import cpu_quota
from lds.platform.linux import cgroup
from lds.runtime import webkit
from tests.conftest import no_webkitgtk, webkit_or_fail

pytestmark = [
    pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host"),
    pytest.mark.skipif(not CAPTURE_PAGE.is_file(), reason="the capture page is not built (npm run build)"),
]
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
SLOWDOWN, TOLERANCE = 3.0, 0.25  # DEFAULT_TOLERANCE, the AC-010 calibration target


def delegated() -> Path | None:
    """The cgroup systemd delegates to LDS (Linux); None on Windows and macOS, whose quota is the runner's duty cycle
    (its job object; WebKit's XPC services)."""
    webkit_or_fail()
    ok, where = cpu_quota.status()
    if not ok:
        pytest.skip(f"{where}: run as lds in systemd-run --scope -p User=lds -p Delegate=yes (docs/DEVELOPMENT.md)")
    return None if cpu_quota.WINDOWS or cpu_quota.MAC else Path(where)


def test_the_runner_and_its_webkit_processes_run_in_the_quota():
    """The runner joins the run's cgroup before WebKit starts: the web and network processes inherit it (the virtual
    display, Xvfb, stays outside); cpu.max is 1/rate of one CPU; the cgroup is gone after the run."""
    base = delegated()
    if base is None:
        pytest.skip("the cgroup's process list is Linux's; on Windows the runner's job object holds them, on macOS its "
                    "duty cycle stops and continues its XPC services (the calibrated slowdown below)")  # fmt: skip
    names: set[str] = set()
    stop = threading.Event()
    with cgroup.cpu_quota(4) as cg:
        assert cg.parent == base and (cg / "cpu.max").read_text().split() == [str(cgroup.PERIOD // 4), str(cgroup.PERIOD)]
        assert "cpu" in (base / "cgroup.subtree_control").read_text().split()
        assert (base / "cgroup.procs").read_text() == ""  # cgroup v2: no processes left in the parent of the quota

        def watch() -> None:
            while not stop.is_set():
                for pid in (cg / "cgroup.procs").read_text().split():
                    try:
                        names.add(Path(f"/proc/{pid}/comm").read_text().strip())
                    except OSError:
                        pass  # exited meanwhile
                time.sleep(0.05)

        t = threading.Thread(target=watch)
        t.start()
        try:
            out = webkit.run({"user_agent": UA}, "about:blank", action="call_async", cgroup=cg,
                             script="await new Promise((r) => setTimeout(r, 2000)); return 'ok';")  # fmt: skip
        finally:
            stop.set()
            t.join()
        assert out["result"] == "ok"
    assert {"python3", "WebKitWebProces", "WebKitNetworkPr"} <= names and "Xvfb" not in names, names
    assert not cg.exists() and not list(base.glob("lds-webkit-*"))


def test_the_calibrated_quota_slows_the_webkit_control_set_by_the_target():
    """Chromium's calibration (A10) with the cgroup quota: the control set on WebKit at rate 1, a target SLOWDOWN times
    slower, iterated until the median relative error is within tolerance; the measured factor is SLOWDOWN within it."""
    base_cg = delegated()
    env = {"user_agent": UA}
    seen: dict[float, dict[str, float]] = {}

    async def measure(rate: float) -> dict[str, float]:
        if rate not in seen:
            seen[rate] = await asyncio.to_thread(engines.webkit_control_set, env, {}, rate, None, timeout_ms=600000)
        return seen[rate]

    async def run():
        base = await measure(1.0)
        target = {n: v * SLOWDOWN for n, v in base.items()}
        return await calibrate(measure, target, tolerance=TOLERANCE, host="test", target_snapshot_id="t")

    cal = asyncio.run(run())
    base, measured = seen[1.0], seen[cal.rate]
    factor = median(measured[n] / base[n] for n in base)
    print(f"{cpu_quota.MECHANISM} rate {cal.rate}: measured x{factor:.2f} (target x{SLOWDOWN}), error {cal.error:.1%}; {cal.iterations}")
    assert cal.status == "within_tolerance" and cal.error <= TOLERANCE, cal
    assert abs(factor - SLOWDOWN) / SLOWDOWN <= TOLERANCE, (factor, cal)
    assert cal.rate > 1 and not (base_cg and list(base_cg.glob("lds-webkit-*")))  # every run's cgroup removed
