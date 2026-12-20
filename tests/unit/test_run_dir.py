"""The run directory (unix sockets, each profile's TMPDIR) stays on disk, and a run's TMPDIR never outlives it."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

from lds.core import paths
from lds.core.errors import LdsError
from lds.runtime.browser.manager import sweep_tmp


def test_long_data_dir_falls_back_to_var_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not TMPDIR (/tmp may be RAM): /var/tmp/lds-<uid>-<digest>, short enough for Chromium's SingletonSocket; on
    Windows the user's own temporary directory (lds-<digest>)."""
    monkeypatch.setattr(paths, "VAR_TMP", tmp_path / "vt")
    (tmp_path / "vt").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "ram"))
    if sys.platform == "win32":
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "vt"))
    long = tmp_path / ("d" * 80)
    run = paths.run_dir(long)
    name = f"lds-{os.getuid()}-" if os.name == "posix" else "lds-"
    assert run.parent == tmp_path / "vt" and run.name.startswith(name)
    assert paths.others_may_open(run) is None
    assert paths.run_dir(long) == run  # the same directory every time


@pytest.mark.skipif(sys.platform == "win32", reason="/var/tmp, which every user shares; Windows: the user's own temp")
def test_fallback_refuses_a_link_or_another_users_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "VAR_TMP", tmp_path)
    long = tmp_path / ("d" * 80)
    run = paths.run_dir(long)
    run.rmdir()
    (tmp_path / "elsewhere").mkdir()
    run.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(LdsError, match="not private"):
        paths.run_dir(long)
    run.unlink()
    monkeypatch.setattr(os, "getuid", lambda: os.geteuid() + 1)  # its directory exists, owned by another user
    other = tmp_path / f"lds-{os.getuid()}-{run.name.rsplit('-', 1)[1]}"
    other.mkdir()
    with pytest.raises(LdsError, match="not private"):
        paths.run_dir(long)


def test_default_var_tmp() -> None:
    assert Path("/var/tmp") == paths.VAR_TMP


def test_sweep_removes_every_tmpdir_but_the_running_ones(tmp_path: Path) -> None:
    for name in ("t-aaaaaaaaaaaaa", "t-bbbbbbbbbbbbb", "a-aaaaaaaaaaaaa", "a-ccccccccccccc"):
        (tmp_path / name / "component").mkdir(parents=True)
    (tmp_path / "x.sock").touch()
    gone = sweep_tmp(tmp_path, {"aaaaaaaaaaaaa-1234-uuid"})
    assert gone == ["a-ccccccccccccc", "t-bbbbbbbbbbbbb"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a-aaaaaaaaaaaaa", "t-aaaaaaaaaaaaa", "x.sock"]
