"""Waiting for processes that are ending."""

from __future__ import annotations

import errno
import time
from collections.abc import Sequence

import psutil


def still_running(procs: Sequence[psutil.Process], timeout: float) -> list[psutil.Process]:
    """Those of `procs` that have not ended after `timeout` seconds. psutil waits on a pidfd, and Linux refuses one
    (EINVAL, which psutil passes on) for a process being reaped at that moment: asked again, it is gone."""
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        try:
            return psutil.wait_procs(procs, timeout=max(0.0, left))[1]
        except OSError as e:
            if e.errno != errno.EINVAL:
                raise
            if left <= 0:
                return [p for p in procs if p.is_running()]
            time.sleep(0.01)
