"""The files a process has mapped, the libraries it opened at run time included: psutil's memory maps, lsof's on macOS
(psutil has none there; lsof lists a mapped library as a "txt" file of the process)."""

import subprocess
import sys

import psutil


def mapped_paths(proc: psutil.Process) -> list[str]:
    if sys.platform != "darwin":
        return [m.path for m in proc.memory_maps()]
    out = subprocess.run(["lsof", "-nP", "-p", str(proc.pid), "-F", "n"], capture_output=True, text=True).stdout
    return [line[1:] for line in out.splitlines() if line.startswith("n/")]
