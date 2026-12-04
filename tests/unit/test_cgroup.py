"""Delegation detection for the WebKit CPU quota (lds.platform.linux.cgroup.status) on a fake cgroup tree; the quota
itself runs in tests/integration/test_webkit_cpu_quota.py (as lds, in a delegated scope)."""

import os
import sys

import pytest

from lds.core.errors import LdsError
from lds.platform.linux import cgroup

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="cgroups are Linux's (Windows: the job object; macOS: none, no user xattrs)"
)


def tree(tmp_path, own: str, controllers: str = "cpu memory pids", delegate: bool = True):
    root = tmp_path / "cgroup"
    base = root / "system.slice" / "lds.service"
    (base / cgroup.LEAF).mkdir(parents=True)
    for f in ("cgroup.procs", "cgroup.subtree_control"):
        (base / f).write_text("")
    (base / "cgroup.controllers").write_text(controllers + "\n")
    if delegate:
        try:
            os.setxattr(base, "user.delegate", b"1")
        except OSError as e:
            pytest.skip(f"no user xattrs on {tmp_path}: {e}")
    proc = tmp_path / "proc-self-cgroup"
    proc.write_text(f"0::{own}\n")
    return root, proc, base


def test_a_delegated_cgroup_with_cpu_is_usable_also_after_the_server_moved_into_its_leaf(tmp_path):
    root, proc, base = tree(tmp_path, "/system.slice/lds.service")
    assert cgroup.status(root, proc) == (True, str(base))
    proc.write_text(f"0::/system.slice/lds.service/{cgroup.LEAF}\n")  # after _prepare: the base is the parent
    assert cgroup.status(root, proc) == (True, str(base))


def test_without_delegation_or_cpu_the_reason_names_delegate_yes(tmp_path):
    root, proc, base = tree(tmp_path, "/system.slice/lds.service", delegate=False)
    ok, why = cgroup.status(root, proc)
    assert not ok and why == f"{cgroup.NEEDS}: {base} {cgroup.UNMARKED}" and "systemd 251+" in why
    root, proc, base = tree(tmp_path / "b", "/system.slice/lds.service", controllers="memory pids")
    ok, why = cgroup.status(root, proc)
    assert not ok and why.startswith(cgroup.NEEDS) and "cpu controller" in why
    proc.write_text("12:cpu:/legacy\n")  # cgroup v1 only
    assert cgroup.status(root, proc) == (False, f"{cgroup.NEEDS}: this host has no cgroup v2 hierarchy")
    # no quota without delegation: refused with the reason, nothing created
    with pytest.raises(LdsError) as e, cgroup.cpu_quota(2, root, proc):
        pass
    assert e.value.code == "cgroup_unavailable" and e.value.message == cgroup.status(root, proc)[1]
    assert not list(base.glob("lds-webkit-*"))


def test_a_failed_removal_never_masks_the_runs_own_error(tmp_path, caplog):
    # on a fake tree the quota cgroup is a plain directory holding cpu.max: its rmdir fails (ENOTEMPTY)
    root, proc, _base = tree(tmp_path, "/system.slice/lds.service")
    with pytest.raises(RuntimeError, match="WebKit timed out"), cgroup.cpu_quota(2, root, proc):
        raise RuntimeError("WebKit timed out")
    assert "lds-webkit-" in caplog.text  # the removal failure is logged, the session reports the timeout
    with pytest.raises(LdsError) as e, cgroup.cpu_quota(2, root, proc):
        pass  # a clean run: the removal failure is the error
    assert (e.value.code, e.value.status) == ("cgroup_busy", 503)


def test_an_os_error_while_moving_the_server_is_an_lds_error(tmp_path):
    root, proc, base = tree(tmp_path, "/system.slice/lds.service")
    (base / "cgroup.procs").write_text("4242\n")
    (base / cgroup.LEAF / "cgroup.procs").mkdir()  # writing the pid fails (EISDIR here; EPERM/EINVAL on a host)
    with pytest.raises(LdsError) as e, cgroup.cpu_quota(2, root, proc):
        pass
    assert (e.value.code, e.value.status) == ("cgroup_unavailable", 503) and str(base) in e.value.message


def test_without_cgroup_kill_a_leftover_process_gets_sigkill(tmp_path, monkeypatch):
    # kernel 5.6-5.13: no cgroup.kill; the run's measurement must not end cgroup_busy because a process outlived it
    import errno
    import signal
    import subprocess

    leftover = subprocess.Popen(["sleep", "60"])
    cg = tmp_path / "quota"
    cg.mkdir()
    (cg / "cgroup.procs").write_text(f"{leftover.pid}\n999999999\n")  # the second one is gone already
    real = type(cg).rmdir

    def rmdir(self):
        if self == cg and leftover.poll() is None:
            raise OSError(errno.EBUSY, "Device or resource busy")
        (cg / "cgroup.procs").unlink(missing_ok=True)
        real(self)

    monkeypatch.setattr(type(cg), "rmdir", rmdir)
    try:
        cgroup._remove(cg)
        assert leftover.wait(5) == -signal.SIGKILL and not cg.exists()
    finally:
        leftover.kill()
