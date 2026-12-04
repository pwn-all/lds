"""A profile's data encrypted at rest with its password: the browser data (user-data) and HOME (NSS database with
client certificates and keys) are one sealed file while the profile is closed (security.crypto, SealWriter).

Crash safety. The marker file `data.unsealed` is the one commit point: with it the plaintext directories are the
profile's data (newer than the sealed file), without it the sealed file is. Opening extracts and authenticates into a
staging directory, moves it into place, syncs, then writes the marker. Sealing writes the new sealed file and syncs it
before it removes the marker, and only then deletes the plaintext. recover() finishes whatever was interrupted: it
seals when the marker is there and removes plaintext leftovers when it is not, and never deletes the only copy.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tarfile
import time
from pathlib import Path, PurePosixPath

import psutil
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from lds.core.errors import LdsError
from lds.core.paths import ProfilePaths, ensure_private_dir, try_lock, unlock
from lds.security.crypto import SealReader, SealWriter
from lds.services.archive import CACHE_DIRS, SKIP_FILES

PARTS = ("user-data", "home")  # archive names of paths.user_data and paths.home


def _fsync_dir(path: Path) -> None:
    if sys.platform == "win32":  # no directory handle to sync: NTFS journals renames and deletions in their order
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync(*dirs: Path) -> None:
    if sys.platform != "win32":
        os.sync()
        return
    for f in (f for d in dirs for f in d.rglob("*") if f.is_file() and not f.is_symlink()):  # Windows has no sync()
        fd = os.open(f, os.O_RDWR)  # FlushFileBuffers needs write access; the "data" filter left the owner rw
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _plain(paths: ProfilePaths) -> tuple[Path, ...]:
    return paths.user_data, paths.home, paths.ephemeral


def _keep(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """What the sealed file keeps: files, directories and links inside the profile (the extraction filter "data"
    refuses the rest, which would leave a sealed file nobody can open); not caches or Chromium's singleton links."""
    name = PurePosixPath(ti.name)
    if name.name in SKIP_FILES or CACHE_DIRS & set(name.parts):
        return None
    if ti.issym() and (ti.linkname.startswith("/") or ".." in PurePosixPath(ti.linkname).parts):
        return None
    return ti if ti.isreg() or ti.isdir() or ti.issym() or ti.islnk() else None


def profile_in_use(lock_path: Path) -> bool:
    """A runtime host holds the profile's lock."""
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        if not try_lock(fd):
            return True
        unlock(fd)
        return False
    finally:
        os.close(fd)


def _browsers(paths: ProfilePaths) -> list[psutil.Process]:
    """This user's Chromium processes on the profile's data (every child process carries the browser's
    --user-data-dir). Another user's process with that argument is not one: it cannot open the 0700 data and LDS
    cannot stop it, so it must not keep the data from being sealed. Matched in the joined command line: headed
    Chromium rewrites its process title (one space-joined string), and the path may contain spaces."""
    flags = [f"--user-data-dir={d} " for d in (paths.user_data, paths.ephemeral)]
    if sys.platform == "win32":  # no uids: the account (another user's process gives no name, psutil: None)
        me = psutil.Process().username()
        return [
            proc
            for proc in psutil.process_iter(["cmdline", "username"])
            if proc.info["username"] == me and any(f in " ".join(proc.info["cmdline"] or ()) + " " for f in flags)
        ]
    uid = os.getuid()
    return [
        proc
        for proc in psutil.process_iter(["cmdline", "uids"])
        if proc.info["uids"] is not None
        and proc.info["uids"].real == uid
        and any(f in " ".join(proc.info["cmdline"] or ()) + " " for f in flags)
    ]


def in_use(paths: ProfilePaths) -> bool:
    """A runtime host holds the profile's lock, or a browser runs on its data (e.g. orphaned after its host died)."""
    return profile_in_use(paths.lock) or bool(_browsers(paths))


def stop_orphans(paths: ProfilePaths, grace: float = 10, timeout: float = 15) -> bool:
    """Wait until nothing runs on the data of a profile whose runtime host is gone. A browser it left (OOM killer, a
    killed start) shuts down by itself, since its DevTools pipe closed; after `grace` s it gets SIGKILL, as nothing
    else will stop it. No SIGTERM: one late in that shutdown makes Chromium exit at once without saving. Browsers
    are not touched while a runtime host holds the lock. False: something still runs on the data after `timeout` s."""
    start = time.monotonic()
    while in_use(paths):
        waited = time.monotonic() - start
        if waited > timeout:
            return False
        if waited > grace and not profile_in_use(paths.lock):
            for proc in _browsers(paths):
                with contextlib.suppress(psutil.Error):
                    proc.kill()
        time.sleep(0.2)
    return True


def seal(paths: ProfilePaths, public: str) -> None:
    tmp = paths.sealed.with_name(paths.sealed.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            writer = SealWriter(f, public)
            with tarfile.open(fileobj=writer, mode="w|") as tar:  # type: ignore[call-overload]
                for name, src in zip(PARTS, (paths.user_data, paths.home), strict=True):
                    if src.is_dir():
                        tar.add(src, arcname=name, filter=_keep)
            writer.finish()
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(paths.sealed)
        _fsync_dir(paths.root)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    paths.unsealed.unlink(missing_ok=True)  # the sealed file is the data from here on
    _fsync_dir(paths.root)
    for d in _plain(paths):
        shutil.rmtree(d, ignore_errors=True)


def unseal(paths: ProfilePaths, key: X25519PrivateKey) -> None:
    """Open the sealed data into the plaintext directories (`key` already checked against the password)."""
    if (
        paths.unsealed.exists() or not paths.sealed.exists()
    ):  # the plaintext is newer (an unfinished seal) or the only copy
        mark_unsealed(paths)
        return
    for d in (*_plain(paths), paths.unsealing):
        shutil.rmtree(d, ignore_errors=True)
    staging = ensure_private_dir(paths.unsealing)
    try:
        with paths.sealed.open("rb") as f:
            reader = SealReader(f, key)
            try:
                with tarfile.open(fileobj=reader, mode="r|") as tar:  # type: ignore[call-overload]
                    tar.extractall(staging, filter="data")
            except (tarfile.TarError, OSError) as e:
                reader.finish()  # damage shows as an authentication failure first
                raise LdsError("bad_sealed_data", f"the profile's encrypted data cannot be opened: {e}") from e
            reader.finish()
        for name, dst in zip(PARTS, (paths.user_data, paths.home), strict=True):
            if (staging / name).is_dir():
                (staging / name).rename(dst)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    for d in (paths.user_data, paths.home):
        ensure_private_dir(d)
    _sync(paths.user_data, paths.home)  # the extracted files are on disk before the marker makes them the data
    mark_unsealed(paths)


def mark_unsealed(paths: ProfilePaths) -> None:
    fd = os.open(paths.unsealed, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(paths.root)


def recover(paths: ProfilePaths, public: str | None) -> None:
    """Finish an interrupted seal or unseal of a profile that is not running. `public`: its key; None, it has no
    password (any more)."""
    paths.sealed.with_name(paths.sealed.name + ".tmp").unlink(missing_ok=True)
    shutil.rmtree(paths.unsealing, ignore_errors=True)
    if public is None:
        if paths.unsealed.exists():  # the password was removed after the data was opened: the plaintext is the data
            paths.sealed.unlink(missing_ok=True)
            paths.unsealed.unlink()
        return
    if paths.unsealed.exists() or not paths.sealed.exists():
        seal(paths, public)
    else:
        for d in _plain(paths):  # an interrupted open or seal: the sealed file is the data
            shutil.rmtree(d, ignore_errors=True)
