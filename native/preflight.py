#!/usr/bin/env python3
"""Can this machine build an engine, and with how many jobs? Every native build recipe asks before it starts (build.sh
and win\\build.cmd of native/chromium and native/webkit), so a machine without the disk or memory stops at once with
what it needs, rather than hours later with a full disk or the OOM killer; the job count follows the memory, not only
the CPUs (a compile job of Blink or WebCore takes up to 2-2.5 GB).

    preflight.py ENGINE OUT [JOBS]    ENGINE: chromium or webkit; OUT: the build's output directory (out/lds,
                                      build-lds, WebKitBuild/Release), which need not exist yet

Prints the job count to use (JOBS when given, else the CPUs the available memory feeds) and exits 0; prints on stderr
what is missing and exits 1 when the machine cannot build. A tree that is already built (OUT/build.ninja) needs only
room for a rebuild.
LDS_PREFLIGHT=warn reports a shortfall and goes on (a machine whose swap or other limits this cannot see).
Standard library only: it runs before any build tool, on Linux, Windows and macOS.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import NamedTuple


class Needs(NamedTuple):
    disk_gb: float  # free disk for a first build: sources, toolchains, the output directory
    rebuild_gb: float  # free disk for a rebuild of an existing tree
    ram_gb: float  # memory below which the build cannot finish (one compile job and the final link)
    job_gb: float  # memory one compile job takes at its peak
    reserve_gb: float  # memory kept for the system and the final link


# Measured on LDS's builds (Chromium 158: the Linux tarball tree with out/lds is about 30 GB, the Windows gclient tree
# 35.5 GB after a full build, out\lds 8.8 GB of it; WebKitGTK 2.54 and the Windows port about 20-25 GB with their
# dependencies), with headroom.
NEEDS = {
    ("chromium", "linux"): Needs(disk_gb=50, rebuild_gb=10, ram_gb=8, job_gb=2.0, reserve_gb=4),
    ("chromium", "win32"): Needs(disk_gb=60, rebuild_gb=15, ram_gb=8, job_gb=2.0, reserve_gb=4),
    ("chromium", "darwin"): Needs(disk_gb=100, rebuild_gb=15, ram_gb=8, job_gb=2.0, reserve_gb=4),
    ("webkit", "linux"): Needs(disk_gb=30, rebuild_gb=8, ram_gb=8, job_gb=2.5, reserve_gb=3),
    ("webkit", "win32"): Needs(disk_gb=50, rebuild_gb=10, ram_gb=8, job_gb=2.5, reserve_gb=3),
    ("webkit", "darwin"): Needs(disk_gb=40, rebuild_gb=10, ram_gb=8, job_gb=2.5, reserve_gb=3),
}
GB = 1024**3


def memory() -> tuple[float, float]:
    """(total, available) memory in GB."""
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):  # MEMORYSTATUSEX
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("avail", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                        ("page_avail", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                        ("virtual_avail", ctypes.c_ulonglong), ("ext", ctypes.c_ulonglong)]  # fmt: skip

        st = Status(length=ctypes.sizeof(Status))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return st.total / GB, st.avail / GB
    if sys.platform == "darwin":
        import subprocess

        total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / GB
        return total, total * 0.8  # shortcut: no cheap "available" on macOS; vm_stat's free+inactive when it matters
    info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
    kb = {k: int(v.split()[0]) for k, v in info.items() if v.split() and v.split()[0].isdigit()}
    # a cgroup's limit (a container, a CI runner) is the machine's memory for this build
    limit = Path("/sys/fs/cgroup/memory.max")
    total = kb["MemTotal"] * 1024
    if limit.is_file() and (v := limit.read_text().strip()).isdigit():
        total = min(total, int(v))
    return total / GB, min(kb.get("MemAvailable", kb["MemTotal"]) * 1024, total) / GB


def cpus() -> int:
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))  # a CI runner's or a container's CPUs, not the host's
    return os.cpu_count() or 1


def check(engine: str, out: Path, jobs: int | None = None) -> tuple[int, list[str]]:
    """(jobs, problems): the job count to use and what this machine lacks (empty: it can build)."""
    need = NEEDS[(engine, "linux" if sys.platform.startswith("linux") else sys.platform)]
    where = out
    while not where.exists() and where.parent != where:  # no output (or tree) yet: its disk is its parent's
        where = where.parent
    if not where.exists():
        return 0, [f"a disk for {out} (there is no {where})"]
    free = shutil.disk_usage(where).free / GB
    disk = need.rebuild_gb if (out / "build.ninja").is_file() else need.disk_gb
    total, avail = memory()
    problems = []
    if free < disk:
        problems.append(f"{disk:g} GB of free disk in {where} (it has {free:.1f} GB)")
    if total < need.ram_gb:
        problems.append(f"{need.ram_gb:g} GB of memory (this machine has {total:.1f} GB)")
    fed = max(1, int((avail - need.reserve_gb) // need.job_gb))  # what the free memory feeds
    use = jobs or min(cpus(), fed)
    if jobs and jobs > fed:
        print(f"preflight: {jobs} jobs may need {jobs * need.job_gb + need.reserve_gb:g} GB of memory, "
              f"{avail:.1f} GB is available: {fed} would fit", file=sys.stderr)  # fmt: skip
    return use, problems


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or argv[0] not in ("chromium", "webkit"):
        print(__doc__, file=sys.stderr)
        return 2
    jobs = int(argv[2]) if len(argv) == 3 and argv[2] else None
    use, problems = check(argv[0], Path(argv[1]).absolute(), jobs)
    if problems:
        print(f"preflight: this machine cannot build {argv[0]}: it needs at least " + "; ".join(problems),
              file=sys.stderr)  # fmt: skip
        if os.environ.get("LDS_PREFLIGHT") != "warn":
            return 1
    print(use)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
