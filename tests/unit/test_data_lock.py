"""Profile password: user-data and HOME sealed at rest, opened with the password; no data lost when a
seal or an open is interrupted at any point (a real SIGKILL), wrong passwords and damaged data refused."""

import hashlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from lds.core.errors import LdsError
from lds.core.paths import ProfilePaths, others_may_open, try_lock
from lds.security import crypto
from lds.services import data_lock

PASSWORD = "correct horse battery"
MARKER = b"session=very-private-cookie-marker"


def profile(tmp_path: Path) -> ProfilePaths:
    paths = ProfilePaths(tmp_path / "profiles", "p1")
    paths.create()
    return paths


def fill(paths: ProfilePaths, generation: int = 0, big: int = 0) -> None:
    (paths.user_data / "Default").mkdir(parents=True, exist_ok=True)
    (paths.user_data / "Default" / "Cookies").write_bytes(MARKER + str(generation).encode())
    (paths.home / ".pki" / "nssdb").mkdir(parents=True, exist_ok=True)
    (paths.home / ".pki" / "nssdb" / "key4.db").write_bytes(b"client key %d" % generation)
    for i in range(big):  # incompressible, so a seal takes long enough to be killed in the middle
        (paths.user_data / "Default" / f"blob{i}").write_bytes(os.urandom(4 << 20))


def tree(paths: ProfilePaths) -> dict[str, str]:
    out = {}
    for base in (paths.user_data, paths.home):
        for f in sorted(base.rglob("*")):
            if f.is_file() and not f.is_symlink():
                out[str(f.relative_to(paths.root))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def test_sealed_at_rest_and_opened_with_the_password(tmp_path):
    paths = profile(tmp_path)
    fill(paths)
    (paths.user_data / "SingletonLock").symlink_to("host-123")  # Chromium's, skipped like in snapshots
    (paths.user_data / "SingletonSocket").symlink_to("/tmp/x/SingletonSocket")
    (paths.user_data / "Default" / "Cache").mkdir()
    (paths.user_data / "Default" / "Cache" / "data_0").write_bytes(b"cached page")
    (paths.user_data / "Default" / "rel").symlink_to("Cookies")  # a link inside the profile stays
    want = {k: v for k, v in tree(paths).items() if "Cache" not in k}
    key = crypto.new_data_key(PASSWORD)
    data_lock.mark_unsealed(paths)
    data_lock.seal(paths, key["public"])

    assert others_may_open(paths.sealed) is None
    assert not paths.user_data.exists() and not paths.home.exists() and not paths.unsealed.exists()
    blob = paths.sealed.read_bytes()
    assert MARKER not in blob and b"Cookies" not in blob and b"client key" not in blob
    assert PASSWORD.encode() not in blob and key["public"] not in key["private"]["ciphertext"]

    with pytest.raises(LdsError) as e:
        crypto.open_data_key(key, "wrong password")
    assert (e.value.code, e.value.status) == ("bad_password", 403)
    data_lock.unseal(paths, crypto.open_data_key(key, PASSWORD))
    assert tree(paths) == want and paths.unsealed.exists()
    assert os.readlink(paths.user_data / "Default" / "rel") == "Cookies"
    assert not (paths.user_data / "SingletonLock").is_symlink() and not (paths.user_data / "Default" / "Cache").exists()
    assert others_may_open(paths.user_data) is None and others_may_open(paths.home) is None

    changed = crypto.wrap_data_key(crypto.open_data_key(key, PASSWORD), "another password")
    assert crypto.open_data_key({**key, "private": changed}, "another password")  # the same key, a new password


def test_damaged_or_foreign_data_is_refused_and_nothing_is_lost(tmp_path):
    paths = profile(tmp_path)
    fill(paths)
    key = crypto.new_data_key(PASSWORD)
    data_lock.seal(paths, key["public"])
    sealed = paths.sealed.read_bytes()
    damaged = bytearray(sealed)
    damaged[len(damaged) // 2] ^= 1
    paths.sealed.write_bytes(bytes(damaged))
    with pytest.raises(LdsError) as e:
        data_lock.unseal(paths, crypto.open_data_key(key, PASSWORD))
    assert e.value.code == "bad_sealed_data"
    assert not paths.unsealed.exists() and not paths.unsealing.exists() and not (paths.user_data / "Default").exists()
    other = crypto.new_data_key(PASSWORD)  # the same password, another profile's key
    paths.sealed.write_bytes(sealed)
    with pytest.raises(LdsError) as e:
        data_lock.unseal(paths, crypto.open_data_key(other, PASSWORD))
    assert e.value.code == "bad_sealed_data" and paths.sealed.read_bytes() == sealed
    data_lock.recover(paths, key["public"])  # leftovers of the failed opens go, the sealed file stays
    data_lock.unseal(paths, crypto.open_data_key(key, PASSWORD))
    assert (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER + b"0"


def test_every_interrupted_state_recovers_the_newest_data(tmp_path):
    """The states a crash can leave between the steps of seal, unseal and setting a password."""
    paths = profile(tmp_path)
    key = crypto.new_data_key(PASSWORD)
    private = crypto.open_data_key(key, PASSWORD)

    fill(paths, 1)  # set password: marker written, key stored, crash before the first seal
    data_lock.mark_unsealed(paths)
    data_lock.recover(paths, key["public"])
    assert paths.sealed.exists() and not paths.user_data.exists()

    data_lock.unseal(paths, private)  # a run changes the data, its stop dies in the middle of the new sealed file
    fill(paths, 2)
    want = tree(paths)
    tmp = paths.sealed.with_name(paths.sealed.name + ".tmp")
    tmp.write_bytes(b"LDSSEAL1 half")
    data_lock.recover(paths, key["public"])
    assert not tmp.exists() and not paths.unsealed.exists()
    data_lock.unseal(paths, private)
    assert tree(paths) == want

    # the new sealed file is in place but the marker is not removed yet: sealed again, same data
    data_lock.recover(paths, key["public"])
    data_lock.unseal(paths, private)
    assert tree(paths) == want

    # the marker is gone and the plaintext half deleted: the sealed file is the data
    fill(paths, 3)
    data_lock.seal(paths, key["public"])
    sealed3 = paths.sealed.read_bytes()
    paths.user_data.mkdir()
    (paths.user_data / "half").write_bytes(b"left over")
    data_lock.recover(paths, key["public"])
    assert not paths.user_data.exists() and paths.sealed.read_bytes() == sealed3

    # an open died while extracting: staging and a moved part are left, no marker
    paths.unsealing.mkdir()
    (paths.unsealing / "x").write_bytes(b"partial")
    paths.user_data.mkdir()
    data_lock.recover(paths, key["public"])
    assert not paths.unsealing.exists() and not paths.user_data.exists()
    data_lock.unseal(paths, private)
    assert (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER + b"3"

    # the password was removed after the data was opened: the plaintext is the data, the sealed copy goes
    data_lock.recover(paths, None)
    assert not paths.sealed.exists() and not paths.unsealed.exists()
    assert (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER + b"3"


SEAL_CHILD = """
import sys
from lds.core.paths import ProfilePaths
from lds.services import data_lock
data_lock.seal(ProfilePaths(__import__("pathlib").Path(sys.argv[1]), "p1"), sys.argv[2])
"""


def _until(condition, child, limit: float = 60) -> None:
    end = time.monotonic() + limit
    while not condition() and child.poll() is None and time.monotonic() < end:
        pass  # a busy wait: the window after the commit is short


def test_a_stop_killed_at_any_moment_loses_no_data(tmp_path):
    """A real SIGKILL of a process that seals, at spread-out moments of its run and at two chosen ones: while the new
    sealed file is written (before the commit) and once the marker is gone (after it). After each, recover() and an
    open give every file of the newest data back."""
    paths = profile(tmp_path)
    fill(paths, 0, big=12)
    key = crypto.new_data_key(PASSWORD)
    private = crypto.open_data_key(key, PASSWORD)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    argv = [sys.executable, "-c", SEAL_CHILD, str(paths.root.parent), key["public"]]
    data_lock.mark_unsealed(paths)
    t0 = time.monotonic()
    subprocess.run(argv, env=env, check=True)
    full = time.monotonic() - t0
    data_lock.unseal(paths, private)
    tmp = paths.sealed.with_name(paths.sealed.name + ".tmp")
    moments = [lambda child, f=i / 10: time.sleep(full * f) for i in range(10)]
    moments += [
        lambda child: _until(tmp.exists, child),
        lambda child: _until(lambda: not paths.unsealed.exists(), child),
    ]
    outcomes = []
    for i, wait in enumerate(moments):
        fill(paths, i + 1)
        want = tree(paths)
        child = subprocess.Popen(argv, env=env)
        wait(child)
        child.kill()  # SIGKILL (Windows: TerminateProcess)
        child.wait()
        if sys.platform == "win32":  # its handles close just after; recover() runs on a profile nothing runs on
            time.sleep(0.1)
        outcomes.append("marker" if paths.unsealed.exists() else "sealed")
        data_lock.recover(paths, key["public"])
        assert not paths.user_data.exists() and not paths.unsealed.exists()
        data_lock.unseal(paths, private)
        assert tree(paths) == want, i
    assert outcomes[-2:] == ["marker", "sealed"], outcomes  # killed before and after the commit


KILLED = -signal.SIGKILL if os.name == "posix" else signal.SIGTERM  # psutil's TerminateProcess exit code
SLEEPER = "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(float(sys.argv[1]))"


def fake_browser(paths: ProfilePaths, seconds: float) -> subprocess.Popen:
    """A process that looks like Chromium on the profile's data and ignores SIGTERM."""
    return subprocess.Popen([sys.executable, "-c", SLEEPER, str(seconds), f"--user-data-dir={paths.user_data}"])


def _wait_seen(paths: ProfilePaths) -> None:
    for _ in range(100):
        if data_lock.in_use(paths):
            return
        time.sleep(0.05)
    raise AssertionError("the fake browser never showed up")


def test_a_browser_left_by_a_dead_runtime_host_is_waited_for_then_killed(tmp_path):
    paths = profile(tmp_path)
    assert not data_lock.in_use(paths) and data_lock.stop_orphans(paths)
    leaving = fake_browser(paths, 0.5)  # shuts down by itself (its DevTools pipe closed): not killed
    _wait_seen(paths)
    assert data_lock.stop_orphans(paths, grace=5, timeout=10)
    assert leaving.wait() == 0
    hung = fake_browser(paths, 60)  # never exits: SIGKILL after the grace period
    _wait_seen(paths)
    t0 = time.monotonic()
    assert data_lock.stop_orphans(paths, grace=0.5, timeout=10)
    assert hung.wait() == KILLED and 0.5 <= time.monotonic() - t0 < 5


def titled(*argv: str) -> subprocess.Popen:
    """A process whose command line is `argv`: one space-joined title on POSIX (as headed Chromium rewrites its own),
    the arguments themselves on Windows (no process titles)."""
    if sys.platform == "win32":
        # not the venv's python.exe: a launcher that runs this one as a child with the same command line
        return subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(30)", *argv])
    return subprocess.Popen(["bash", "-c", f'exec -a "{" ".join(argv)}" sleep 30'])


def test_only_this_users_browsers_on_the_data_count(tmp_path, monkeypatch):
    """A process of another user with the profile's --user-data-dir does not keep the data from being sealed; a
    browser whose rewritten process title splits a path with spaces is still found; a longer path is not this one."""
    paths = ProfilePaths(tmp_path / "My Data" / "profiles", "p1")
    paths.create()
    proc = titled("chrome", "--type=renderer", f"--user-data-dir={paths.user_data}")
    other = titled("chrome", f"--user-data-dir={paths.user_data}-old")
    try:
        _wait_seen(paths)
        assert [p.pid for p in data_lock._browsers(paths)] == [proc.pid]
        if sys.platform == "win32":  # as if they ran as another user: this process's account is another one
            name = psutil.Process.username
            monkeypatch.setattr(psutil.Process, "username", lambda p: "other" if p.pid == os.getpid() else name(p))
        else:
            monkeypatch.setattr(data_lock.os, "getuid", lambda: os.geteuid() + 1)
        assert not data_lock.in_use(paths)
        assert data_lock.stop_orphans(paths, grace=0, timeout=0.5) and proc.poll() is None  # not ours: not killed
    finally:
        for p in (proc, other):
            p.kill()
            p.wait()


def test_a_browser_of_a_live_runtime_host_is_not_touched(tmp_path):
    paths = profile(tmp_path)
    owned = fake_browser(paths, 60)
    fd = os.open(paths.lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        assert try_lock(fd)  # as a runtime host holds it
        assert data_lock.in_use(paths)
        assert not data_lock.stop_orphans(paths, grace=0, timeout=0.5)
        assert owned.poll() is None
    finally:
        os.close(fd)
        owned.kill()
        owned.wait()
