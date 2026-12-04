"""A WebKit run's CPU quota, the OS mechanism of each platform: on Linux a cgroup v2 cpu.max where systemd delegates a
cgroup to LDS (lds.platform.linux.cgroup): the run's process tree shares 1/rate of one CPU; on Windows a duty cycle
of the runner's job object (runner_win.cap_cpu), which holds WebDriver, MiniBrowser and WebKit's processes: they run
1/rate of every 10 ms, as Chromium's DevTools throttling runs its renderer's main thread (the job's own hard CPU cap
left work of tens of milliseconds unthrottled). On macOS, which has neither, the same duty cycle with SIGSTOP and
SIGCONT of the run's WebKit processes (runner_mac.cap_cpu: WebKit's XPC services, found by the run's mark)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
MECHANISM = "job object duty cycle" if WINDOWS else "SIGSTOP/SIGCONT duty cycle" if MAC else "cgroup cpu.max"


def status() -> tuple[bool, str]:
    """(True, where) when LDS may cap a WebKit run's CPU; else (False, why)."""
    if WINDOWS:
        return True, "the WebKit runner's job object (a duty cycle of its processes)"
    if MAC:
        return True, "the WebKit runner's XPC services (a SIGSTOP/SIGCONT duty cycle of them)"
    if sys.platform.startswith("linux"):
        from lds.platform.linux import cgroup

        return cgroup.status()
    return False, f"no CPU quota mechanism on {sys.platform} yet"


@contextmanager
def cpu_quota(rate: float) -> Iterator[Path | float]:
    """What webkit.run's `cgroup` takes for 1/rate of one CPU: a new cgroup the runner joins (Linux, removed
    afterwards), or the rate itself, which runner_win sets on its job object (Windows) and runner_mac on its XPC
    services (macOS)."""
    if WINDOWS or MAC:
        yield float(rate)
        return
    from lds.platform.linux import cgroup

    with cgroup.cpu_quota(rate) as cg:
        yield cg
