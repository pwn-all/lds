"""Filesystem layout of the data directory and safe path helpers."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import tempfile
from pathlib import Path

from lds.core.errors import LdsError


def try_lock(fd: int) -> bool:
    """An exclusive, non-blocking lock on the open file `fd` (flock on POSIX, the first byte's msvcrt lock on Windows):
    False when another process holds it. The lock goes with the process."""
    if sys.platform == "win32":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform == "win32":  # no modes: a DACL of this user, SYSTEM and Administrators only
        from lds.platform import windows

        windows.make_private(str(path))
    else:
        path.chmod(0o700)
    return path


def others_may_open(path: Path) -> str | None:
    """None when only this user may open `path` (a file or directory); else the fix of its group or other mode bits
    (POSIX) or who else may (Windows: an owner or DACL beyond this user, SYSTEM and Administrators). FileNotFoundError
    when it is missing."""
    mode = path.stat().st_mode
    if sys.platform == "win32":  # no modes: the DACL
        from lds.platform import windows

        return windows.others_may_open(str(path))
    return "chmod go-rwx" if mode & 0o077 else None


def lock_data_dir(data_dir: Path) -> int:
    """Exclusive lock on the data directory (one server, or a maintenance command, at a time); returns the fd."""
    fd = os.open(data_dir / "lds.lock", os.O_RDWR | os.O_CREAT, 0o600)
    if not try_lock(fd):
        os.close(fd)
        raise LdsError("data_dir_locked", f"another LDS server uses {data_dir}")
    return fd


def safe_join(base: Path, *parts: str) -> Path:
    """Join untrusted parts under base; refuse anything that escapes it."""
    target = base.joinpath(*parts).resolve()
    root = base.resolve()
    if target != root and root not in target.parents:
        raise LdsError("path_traversal", f"path escapes {root}", status=400)
    return target


VAR_TMP = Path("/var/tmp")  # noqa: S108 - on disk (FHS), unlike a RAM /tmp; run_dir checks owner and type


def run_dir(data_dir: Path) -> Path:
    """Directory for unix sockets and the profiles' TMPDIR; falls back to a short per-user path under /var/tmp
    (sun_path is 108 bytes)."""
    candidate = data_dir / "run"
    # Longest use: Chromium's <run>/t-<13>/.org.chromium.Chromium.XXXXXX/SingletonSocket (62 chars + base).
    if len(str(candidate)) + 62 < 104:
        return ensure_private_dir(candidate)
    digest = hashlib.sha256(str(data_dir).encode()).hexdigest()[:10]
    if sys.platform == "win32":  # the user's own temporary directory (its ACL keeps other users out)
        return ensure_private_dir(Path(tempfile.gettempdir()) / f"lds-{digest}")
    short = VAR_TMP / f"lds-{os.getuid()}-{digest}"
    short.mkdir(mode=0o700, exist_ok=True)
    st = short.lstat()  # a world-writable parent: refuse another user's directory or a link before using it
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise LdsError("unsafe_run_dir", f"{short} is not private to this user")
    short.chmod(0o700)
    return short


class ProfilePaths:
    def __init__(self, profiles_dir: Path, profile_id: str) -> None:
        self.root = profiles_dir / profile_id

    @property
    def user_data(self) -> Path:
        return self.root / "user-data"

    @property
    def ephemeral(self) -> Path:
        """user-data of a profile that keeps no site data: new at every start, deleted at stop."""
        return self.root / "user-data.ephemeral"

    @property
    def sealed(self) -> Path:
        """user-data and home of a profile with a password, encrypted while it is closed (services.data_lock)."""
        return self.root / "data.sealed"

    @property
    def unsealed(self) -> Path:
        """Marker: the plaintext user-data and home are the data (opened, not sealed again yet)."""
        return self.root / "data.unsealed"

    @property
    def unsealing(self) -> Path:
        return self.root / "data.unsealing"

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def lock(self) -> Path:
        return self.root / "lds.lock"

    def create(self) -> None:
        for p in (self.root, self.user_data, self.home, self.logs):
            ensure_private_dir(p)
