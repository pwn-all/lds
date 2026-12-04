"""CPU quota for a WebKit Device Lab run: an OS mechanism, cgroup v2 cpu.max on a child cgroup of the subtree systemd
delegates to the LDS service (Delegate=yes). The quota caps the whole process tree that joins it (the WebKit runner,
its WebKitWebProcess and WebKitNetworkProcess, all their threads) to 1/rate of one CPU; it is not Chromium's DevTools
rate, which slows only a page's main thread."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import signal
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from lds.core.errors import LdsError

ROOT = Path("/sys/fs/cgroup")
PROC = Path("/proc/self/cgroup")
# cgroup v2 "no internal processes": a cgroup with processes of its own cannot enable controllers for its children,
# so the server's processes move into this leaf first
LEAF = "lds-server"
PERIOD = 20_000  # µs; at the highest rate (20) the quota is the kernel's 1 ms minimum
NEEDS = "lds.service needs Delegate=yes"
# systemd marks a delegated cgroup with user.delegate since 251 (user xattrs on cgroupfs: kernel 5.6+); older, unmarked
UNMARKED = "is not delegated to LDS (no user.delegate mark: Delegate=yes on systemd 251+, kernel 5.6+)"
_prepare_lock = threading.Lock()
log = logging.getLogger(__name__)


def status(root: Path = ROOT, proc: Path = PROC) -> tuple[bool, str]:
    """(True, the delegated cgroup) when LDS may run a process under a cpu.max quota; else (False, why). Delegated:
    systemd marked it (user.delegate, Delegate=yes), this user may write it, and its cpu controller is available."""
    try:
        line = next(ln for ln in proc.read_text(encoding="utf-8").splitlines() if ln.startswith("0::"))
    except (OSError, StopIteration):
        return False, f"{NEEDS}: this host has no cgroup v2 hierarchy"
    own = root / line[3:].strip().lstrip("/")
    base = own.parent if own.name == LEAF else own  # the server moved into its leaf before
    try:
        marked = os.getxattr(base, "user.delegate") == b"1"
    except OSError:
        marked = False
    if not marked:
        return False, f"{NEEDS}: {base} {UNMARKED}"
    if not all(os.access(base / f, os.W_OK) for f in (".", "cgroup.procs", "cgroup.subtree_control")):
        return False, f"{NEEDS}: {base} is delegated, but not writable by this user"
    try:
        controllers = (base / "cgroup.controllers").read_text(encoding="utf-8").split()
    except OSError as e:
        return False, f"{NEEDS}: {base}: {e.strerror}"
    if "cpu" not in controllers:
        return False, f"{NEEDS}: the cpu controller is not delegated to {base}"
    return True, str(base)


def _prepare(base: Path) -> None:
    """Moves every process of `base` into its leaf, then enables the cpu controller for base's children."""
    try:
        _enable_cpu(base)
    except OSError as e:  # EPERM/EINVAL moving a pid: a session failure with the reason, not a raw OSError
        raise LdsError("cgroup_unavailable", f"{base}: {e.strerror or e}", status=503) from e


def _enable_cpu(base: Path) -> None:
    with _prepare_lock:
        if "cpu" in (base / "cgroup.subtree_control").read_text(encoding="utf-8").split():
            return
        (base / LEAF).mkdir(exist_ok=True)
        for _ in range(10):  # a process the server starts meanwhile lands in base again: move it too
            for pid in (base / "cgroup.procs").read_text(encoding="utf-8").split():
                with contextlib.suppress(ProcessLookupError):  # exited meanwhile
                    (base / LEAF / "cgroup.procs").write_text(pid, encoding="utf-8")
            try:
                (base / "cgroup.subtree_control").write_text("+cpu", encoding="utf-8")
                return
            except OSError as e:
                if e.errno != errno.EBUSY:
                    raise
        raise LdsError(
            "cgroup_busy", f"{base} keeps getting new processes: cannot enable the cpu controller", status=503
        )


@contextmanager
def cpu_quota(rate: float, root: Path = ROOT, proc: Path = PROC) -> Iterator[Path]:
    """A new child cgroup of the delegated one with cpu.max = 1/rate of one CPU, removed afterwards (its leftover
    processes killed). A process joins it by writing its pid to <cgroup>/cgroup.procs; its children follow."""
    ok, where = status(root, proc)
    if not ok:
        raise LdsError("cgroup_unavailable", where, status=503, hint="see docs/TROUBLESHOOTING.md (CPU quota)")
    base = Path(where)
    _prepare(base)
    cg = base / f"lds-webkit-{uuid.uuid4().hex[:12]}"
    try:
        cg.mkdir()
        (cg / "cpu.max").write_text(f"{max(1000, round(PERIOD / rate))} {PERIOD}", encoding="utf-8")
    except OSError as e:
        with contextlib.suppress(OSError):
            cg.rmdir()
        raise LdsError("cgroup_unavailable", f"{cg}: {e.strerror or e}", status=503) from e
    try:
        yield cg
    except BaseException:
        try:  # the run's own error (a WebKit timeout, say) is what the session reports
            _remove(cg)
        except LdsError as e:
            log.warning("%s", e.message)
        raise
    _remove(cg)


def gpu_cgroup(name: str, root: Path = ROOT, proc: Path = PROC) -> Path:
    """A child cgroup `lds-gpu-<name>` of the delegated one for a browser's GPU process: the runtime
    makes it at the browser's start, moves the GPU process in (join) and removes it at the stop (remove)."""
    ok, where = status(root, proc)
    if not ok:
        raise LdsError("cgroup_unavailable", where, status=503, hint="see docs/TROUBLESHOOTING.md (CPU quota)")
    base = Path(where)
    _prepare(base)
    cg = base / f"lds-gpu-{name}"
    try:
        cg.mkdir(exist_ok=True)
    except OSError as e:
        raise LdsError("cgroup_unavailable", f"{cg}: {e.strerror or e}", status=503) from e
    return cg


def set_share(cg: Path, rate: float, cpus: int | None = None) -> None:
    """cpu.max = 1/rate of this host's CPUs (rate 1: no limit), for a process whose renderer threads use many of them
    (SwiftShader in Chromium's GPU process)."""
    quota = round(PERIOD * (cpus or os.cpu_count() or 1) / rate)
    (cg / "cpu.max").write_text(f"{'max' if rate <= 1 else max(1000, quota)} {PERIOD}", encoding="utf-8")


def join(cg: Path, pids: list[int]) -> list[int]:
    """Moves the processes (with all their threads) into `cg`; the ones that exited meanwhile are left out."""
    moved = []
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            (cg / "cgroup.procs").write_text(str(pid), encoding="utf-8")
            moved.append(pid)
    return moved


def remove(cg: Path) -> None:
    """Removes a cgroup of gpu_cgroup once its processes are gone (killing what is left)."""
    _remove(cg)


def _remove(cg: Path) -> None:
    for _ in range(100):
        try:
            cg.rmdir()
            return
        except OSError as e:
            if e.errno != errno.EBUSY:
                raise LdsError("cgroup_busy", f"{cg}: {e.strerror or e}", status=503) from e
        with contextlib.suppress(OSError):  # WebKit's processes may outlive the runner briefly
            if (cg / "cgroup.kill").exists():
                (cg / "cgroup.kill").write_text("1", encoding="utf-8")
            else:  # cgroup.kill is 5.14+: on 5.6-5.13 each process gets SIGKILL
                for pid in (cg / "cgroup.procs").read_text(encoding="utf-8").split():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(int(pid), signal.SIGKILL)
        time.sleep(0.05)
    raise LdsError("cgroup_busy", f"{cg} still has processes after the run", status=503)
