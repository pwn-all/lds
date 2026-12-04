"""native/preflight.py: a machine without the disk or memory for a build stops before it starts, with what it needs;
the job count follows the available memory, not only the CPUs."""

import importlib.util
from collections import namedtuple
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("preflight", REPO / "native/preflight.py")
pf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pf)
Usage = namedtuple("Usage", "total used free")


def machine(monkeypatch, free_gb, total_gb, avail_gb, cpus):
    monkeypatch.setattr(pf.sys, "platform", "linux")
    monkeypatch.setattr(pf.shutil, "disk_usage", lambda p: Usage(0, 0, free_gb * pf.GB))
    monkeypatch.setattr(pf, "memory", lambda: (total_gb, avail_gb))
    monkeypatch.setattr(pf, "cpus", lambda: cpus)


def test_jobs_follow_the_memory_and_a_small_machine_is_told_what_it_needs(tmp_path, monkeypatch, capsys):
    out = tmp_path / "chromium-1.2.3.4" / "out" / "lds"  # not there yet: the disk of its first existing parent
    machine(monkeypatch, free_gb=200, total_gb=64, avail_gb=60, cpus=32)
    assert pf.check("chromium", out) == (28, [])  # (60 - 4) / 2: memory, not the 32 CPUs
    machine(monkeypatch, free_gb=200, total_gb=16, avail_gb=14, cpus=4)  # a CI runner: its 4 CPUs
    assert pf.check("chromium", out) == (4, [])
    machine(monkeypatch, free_gb=14, total_gb=7, avail_gb=6, cpus=4)
    _jobs, problems = pf.check("chromium", out)
    assert problems == [
        f"50 GB of free disk in {tmp_path} (it has 14.0 GB)",
        "8 GB of memory (this machine has 7.0 GB)",
    ]
    assert pf.main(["chromium", str(out)]) == 1 and "cannot build chromium" in capsys.readouterr().err
    monkeypatch.setenv("LDS_PREFLIGHT", "warn")
    assert pf.main(["chromium", str(out)]) == 0 and capsys.readouterr().out.strip() == "1"


def test_a_built_tree_needs_room_for_a_rebuild_and_given_jobs_are_kept(tmp_path, monkeypatch, capsys):
    out = tmp_path / "build-lds"
    out.mkdir()
    (out / "build.ninja").write_text("")
    machine(monkeypatch, free_gb=12, total_gb=32, avail_gb=20, cpus=16)
    assert pf.check("webkit", out) == (6, [])  # 8 GB for a rebuild; (20 - 3) / 2.5 jobs
    assert pf.check("webkit", out, 12) == (12, []) and "6 would fit" in capsys.readouterr().err
