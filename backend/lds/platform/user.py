"""Who LDS runs as: root on POSIX, an administrator on Windows (whose token may change anything) is the privileged
user LDS refuses to serve as, and the doctor names."""

from __future__ import annotations

import os
import sys


def privileged() -> bool:
    if sys.platform == "win32":
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def label() -> str:
    """This user as the doctor prints it: the uid on POSIX, the account name on Windows."""
    if sys.platform == "win32":
        return os.environ.get("USERNAME", "this user")
    return f"uid {os.geteuid()}"
