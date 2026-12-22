"""Waiting for processes to end (lds.platform.process)."""

import errno
import subprocess
import sys

import psutil
import pytest

from lds.platform import process


def sleeper() -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def test_the_ended_are_left_out_and_the_running_named() -> None:
    with sleeper() as ended, sleeper() as running:
        procs = [psutil.Process(ended.pid), psutil.Process(running.pid)]
        try:
            ended.kill()
            assert process.still_running(procs, 0.5) == [procs[1]]
        finally:
            running.kill()
        assert process.still_running(procs, 5) == []


def test_a_process_being_reaped_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def wait_procs(procs, timeout):
        calls.append(timeout)
        if len(calls) < 3:
            raise OSError(errno.EINVAL, "Invalid argument")
        return procs, []

    monkeypatch.setattr(psutil, "wait_procs", wait_procs)
    assert process.still_running([psutil.Process()], 5) == []
    assert len(calls) == 3 and all(0 < t <= 5 for t in calls)


def test_the_time_limit_holds_while_it_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(procs, timeout):
        raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(psutil, "wait_procs", refused)
    me = psutil.Process()
    assert process.still_running([me], 0.05) == [me]


def test_other_errors_are_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(procs, timeout):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(psutil, "wait_procs", denied)
    with pytest.raises(PermissionError):
        process.still_running([psutil.Process()], 1)
