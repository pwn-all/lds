"""The logical CPUs a browser's process tree may run on (resource_limits.cpu_cores): with as many as the
profile's navigator.hardwareConcurrency, Web Workers and V8's threads have the cores the page is told about, so timing
parallel work shows the profile's count, not this host's. Each OS's mechanism, inherited by every child process:

- Linux: sched_setaffinity in the child before exec (lds.runtime.host). Chromium counts CPUs by that mask
  (base/system/sys_info_posix.cc, sched_getaffinity), so its pools and navigator.cpuPerformance follow it;
- Windows: the runtime host's job object (JOB_OBJECT_LIMIT_AFFINITY, runner_win.kill_with_this_process), which holds
  Chromium and every process it starts;
- macOS: none (thread affinity tags are hints, no process may be held to a set of CPUs): not applied, validation says.

SwiftShader's workers stay on the set with patch 0093 only (applies): a build without it is not pinned.

A profile without cpu_cores is pinned by default to its hardwareConcurrency when that is below this host's count, and
never to fewer than MIN_CORES (cores). A set never exceeds this process's own allowed CPUs
(a container's cpuset included: sched_getaffinity reports it)."""

from __future__ import annotations

import hashlib
import math
import os
import sys
from collections.abc import Iterable


def supported() -> bool:
    return sys.platform.startswith("linux") or sys.platform == "win32"


def applies(features: Iterable[str]) -> bool:
    """cpu_cores is applied: an OS with process affinity and a build whose SwiftShader keeps to it (patch 0093: before
    it Windows' never started its threads in the job and the page hung, Linux's left for CPUs 0..N-1)."""
    return supported() and "swiftshader_affinity" in features


def host_cpus() -> list[int]:
    """The logical CPUs this process may run on, in order."""
    if hasattr(os, "sched_getaffinity"):
        return sorted(os.sched_getaffinity(0))
    n = os.cpu_count() or 1
    # shortcut: a Windows job's affinity is one processor group's mask (mask), so its first 64 CPUs; a host of several
    # groups is not checked yet
    return list(range(min(n, 64) if sys.platform == "win32" else n))


MIN_CORES = 3  # a browser held to 1 or 2 logical CPUs hangs on Windows


def cores(cpu_cores: float | None, hardware_concurrency: int | None, host: int) -> int | None:
    """How many of the `host`'s logical CPUs a profile's browser is held to: resource_limits.cpu_cores (a fraction
    counts as a whole one), else its hardwareConcurrency where that is below the host's (the default), at least
    MIN_CORES; None: not held (every CPU)."""
    n = math.ceil(cpu_cores or 0)
    if not n and hardware_concurrency and hardware_concurrency < host:
        n = hardware_concurrency
    return max(n, MIN_CORES) if n else None


def choose(cores: float | None, key: str) -> list[int]:
    """`cores` logical CPUs (rounded up) of this host's, starting at one `key` (the profile id) picks, so profiles
    pinned at once spread over the host; [] for none or all of them (nothing to restrict)."""
    cpus = host_cpus()
    n = math.ceil(cores or 0)
    if n <= 0 or n >= len(cpus):
        return []
    start = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % len(cpus)
    return sorted((cpus * 2)[start : start + n])


def mask(cpus: list[int]) -> int:
    """The Windows affinity mask of `cpus` (one processor group: up to 64 logical CPUs)."""
    return sum(1 << c for c in cpus if c < 64)


def pin_this_process(cpus: list[int]) -> None:
    """Linux: hold this process (and what it execs and starts) to `cpus`; a no-op elsewhere or without any."""
    if cpus and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, cpus)
