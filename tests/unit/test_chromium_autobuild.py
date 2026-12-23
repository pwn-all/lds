"""packaging/chromium_autobuild.py, the weekly Chromium rebuild: version check, lock, free-space threshold, disk
hygiene, the "rebase needed" stop (no fuzz), idempotent reruns and the acceptance; LDS shows the candidate in doctor
and capabilities but never discovers it as a build (the switch is manual)."""

import sys

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the autobuild is a systemd timer of Linux hosts", allow_module_level=True)

import base64
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shutil
import subprocess
import urllib.error
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from lds.runtime.browser import discovery
from lds.services.capabilities import capability_report

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("chromium_autobuild", REPO / "packaging/chromium_autobuild.py")
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)

V = "158.0.8127.36"
B_TXT = "l1\nl2\nl3\nl4\nl5\nl6\nl7\n"
OK_PATCH = "--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"
# made against a b.txt whose first line was "L1": applies with fuzz 1, which build.sh no longer allows
FUZZY_PATCH = "--- a/b.txt\n+++ b/b.txt\n@@ -1,7 +1,7 @@\n L1\n l2\n l3\n-l4\n+l4 patched\n l5\n l6\n l7\n"
JUNIT = (
    '<testsuites><testsuite name="pytest">'
    '<testcase classname="tests.integration.test_native_a" name="test_ok"/>'
    "{extra}</testsuite></testsuites>"
)
SKIPPED = '<testcase classname="tests.integration.test_native_a" name="test_skip"><skipped message="x"/></testcase>'


@pytest.fixture(autouse=True)
def build_lock(tmp_path, monkeypatch):
    """build.sh's host-wide lock in the test's own directory: a real build on this host never makes a test busy."""
    lock = tmp_path / "build.lock"
    monkeypatch.setenv("LDS_BUILD_LOCK", str(lock))
    monkeypatch.setenv("LDS_NINJA", "/bin/false")  # these fixtures must stop before any build step
    monkeypatch.setenv("LDS_PREFLIGHT", "warn")  # fixture trees: whatever disk and memory the test host has
    return lock


def fail(*_a, **_k):
    raise AssertionError("must not be called")


def stable(*versions):
    return json.dumps({"versions": [{"name": f"chrome/platforms/linux/channels/stable/versions/{v}", "version": v}
                                    for v in versions]})  # fmt: skip


def install(opt, name, version, sha=None):
    """A build dir as build.sh installs it; `sha` other than the binary's makes it unverified."""
    d = opt / name
    d.mkdir(parents=True)
    (d / "chrome").write_bytes(b"\x7fELF " + name.encode())
    (d / "chrome").chmod(0o755)
    digest = sha or hashlib.sha256((d / "chrome").read_bytes()).hexdigest()
    (d / "lds-build.json").write_text(json.dumps({"chromium_version": version, "chrome_sha256": digest, "patches": []}))
    return d


def make_args(tmp_path, **kw):
    repo = tmp_path / "repo"
    patches = repo / "native/chromium/patches"
    patches.mkdir(parents=True)
    for f in ("build.sh", "patchtool.py"):
        shutil.copy(REPO / "native/chromium" / f, repo / "native/chromium" / f)
    shutil.copy(REPO / "native/ninja.sh", repo / "native/ninja.sh")
    shutil.copy(REPO / "native/preflight.py", repo / "native/preflight.py")
    (repo / "native/chromium/args.gn").write_text("is_debug = false\n")
    (patches / "0001-ok.patch").write_text(OK_PATCH)
    (patches / "0002-fuzzy.patch").write_text(FUZZY_PATCH)
    for d in ("state", "opt"):
        (tmp_path / d).mkdir()
    values = {"check_only": False, "state_dir": tmp_path / "state", "opt_root": tmp_path / "opt", "repo": repo,
              "min_free_gb": 0, "jobs": 1, "test_user": pwd.getpwuid(os.getuid()).pw_name,
              "test_python": Path("/nonexistent/python")}  # fmt: skip
    return Namespace(**{**values, **kw})


def tiny_tree(src):
    """A source tree with the toolchains build.sh checks for in place, so it reaches the patches with no download."""
    for f in ("third_party/llvm-build/Release+Asserts/bin/clang", "third_party/node/linux/node-linux-x64/bin/node",
              "third_party/dawn/tools/golang/linux-amd64/bin/go", "out/gn-bin/gn",
              "third_party/cpython3/host/bin/python3"):  # fmt: skip
        (src / f).parent.mkdir(parents=True, exist_ok=True)
        (src / f).write_text("#!/bin/sh\n")
        (src / f).chmod(0o755)
    for d in ("third_party/rust-toolchain", "build/linux/debian_bullseye_amd64-sysroot"):
        (src / d).mkdir(parents=True)
    # zxing-cpp and kvazaar count as unpacked when their markers hold build.sh's pins (else downloads from GitHub)
    script = (REPO / "native/chromium/build.sh").read_text()
    for name in ("zxing", "kvazaar"):
        pin = re.search(rf"^{name.upper()}_SHA256=(\w+)$", script, re.M).group(1)
        (src / f"third_party/lds_{name}/src").mkdir(parents=True)
        (src / f"third_party/lds_{name}/src/.lds-sha256").write_text(pin + "\n")
    (src / "a.txt").write_text("one\ntwo\nthree\n")
    (src / "b.txt").write_text(B_TXT)


def test_versions_compare_as_numbers_and_answers_parse_strictly():
    assert ab.vkey("157.0.8103.100") > ab.vkey("157.0.8103.78") and ab.vkey("158.0.1.0") > ab.vkey("157.9.9999.99")
    for bad in ("158.0.8127", "158.0.8127.36; id", ""):
        with pytest.raises(ValueError):
            ab.vkey(bad)
    assert ab.parse_stable(stable("157.0.8103.78", V, "159.0.x.1")) == V  # the highest well-formed one
    with pytest.raises(ValueError):
        ab.parse_stable('{"versions": []}')

    deps = (
        "vars = {\n  'dawn_revision': '" + "d" * 40 + "',\n}\n"
        "  'src/third_party/node/linux': {\n      'objects': [\n          {\n"
        "              'object_name': '" + "a" * 40 + "',\n              'sha256sum': '" + "b" * 64 + "',\n"
        "          },\n      ],\n  },\n  'src/third_party/node/mac': {'object_name': '" + "f" * 40 + "'},\n"
    )
    answers = {
        f"{ab.TARBALLS}chromium-{V}-lite.tar.xz.hashes": f"md5  00  chromium-{V}-lite.tar.xz\n"
        f"sha256  {'c' * 64}  chromium-{V}-lite.tar.xz\n",
        f"https://chromium.googlesource.com/chromium/src/+/refs/tags/{V}/DEPS?format=TEXT": base64.b64encode(
            deps.encode()
        ).decode(),
        f"https://dawn.googlesource.com/dawn/+/{'d' * 40}/DEPS?format=TEXT": base64.b64encode(
            b"vars = {\n  'dawn_go_version': 'version:3@1.26.6',\n}\n"
        ).decode(),
        "https://dl.google.com/go/go1.26.6.linux-amd64.tar.gz.sha256": "e" * 64,
    }
    assert ab.pins(V, answers.__getitem__) == {
        "CHROMIUM_VERSION": V, "TARBALL": f"chromium-{V}-lite.tar.xz", "TARBALL_SHA256": "c" * 64,
        "NODE_GCS_OBJECT": "a" * 40, "NODE_SHA256": "b" * 64, "GO_VERSION": "1.26.6", "GO_SHA256": "e" * 64,
    }  # fmt: skip
    # bash sources the VERSION file: a value outside its pattern stops the run instead of reaching it
    key = "https://dawn.googlesource.com/dawn/+/" + "d" * 40 + "/DEPS?format=TEXT"
    answers[key] = base64.b64encode(b"'dawn_go_version': 'version:3@1.26.6$(id)',").decode()
    with pytest.raises(ValueError, match="dawn_go_version"):
        ab.pins(V, answers.__getitem__)


def test_junit_results_are_counted(tmp_path):
    extra = (
        '<testcase classname="tests.integration.test_native_b" name="test_bad"><failure message="x"/></testcase>'
        '<testcase classname="tests.integration.test_native_b" name="test_setup"><error message="y"/></testcase>'
    )
    (tmp_path / "junit.xml").write_text(JUNIT.format(extra=SKIPPED + extra))
    assert ab.parse_junit(tmp_path / "junit.xml") == {
        "passed": 1, "failed": 1, "errors": 1, "skipped": 1,
        "failures": ["tests.integration.test_native_b::test_bad", "tests.integration.test_native_b::test_setup"],
        "skips": ["tests.integration.test_native_a::test_skip"],
    }  # fmt: skip


def test_one_run_at_a_time(tmp_path, monkeypatch, capsys):
    a = make_args(tmp_path)
    fd = ab.lock(a.state_dir)
    assert fd is not None and ab.lock(a.state_dir) is None
    monkeypatch.setattr(ab, "fetch", fail)
    assert ab.run(a) == 0 and "another run holds" in capsys.readouterr().err
    os.close(fd)
    again = ab.lock(a.state_dir)
    assert again is not None
    os.close(again)


def test_no_newer_version_builds_nothing(tmp_path, monkeypatch, capsys):
    a = make_args(tmp_path)
    install(a.opt_root, f"lds-chromium-{V}", V)
    install(a.opt_root, "lds-chromium-159.0.1.1", "159.0.1.1", sha="ab" * 32)  # unverified: not an installed build
    install(a.opt_root, "lds-chromium-160.0.1.1-candidate", "160.0.1.1")  # a candidate is not installed either
    assert ab.installed(a.opt_root) == [V]
    monkeypatch.setattr(ab, "fetch", lambda url: stable(V, "157.0.8103.78"))
    monkeypatch.setattr(ab, "build", fail)
    monkeypatch.setattr(ab, "pins", fail)
    assert ab.run(a) == 0 and "no newer version" in capsys.readouterr().err
    assert [p.name for p in a.state_dir.iterdir()] == [".lock"]
    # a newer Stable: --check-only says so and changes nothing
    monkeypatch.setattr(ab, "fetch", lambda url: stable("158.0.8127.50"))
    assert ab.run(Namespace(**{**vars(a), "check_only": True})) == 0
    assert "158.0.8127.50 is newer" in capsys.readouterr().err and [p.name for p in a.state_dir.iterdir()] == [".lock"]


def test_disk_hygiene_and_the_free_space_threshold(tmp_path, monkeypatch, capsys):
    a = make_args(tmp_path, min_free_gb=10**9)
    for v in ("154.0.1.1", "155.0.1.1", "156.0.1.1", "157.0.1.1"):
        (a.state_dir / v / "work").mkdir(parents=True)
        install(a.opt_root, f"lds-chromium-{v}-candidate", v)
    accepted = {"version": "155.0.1.1", "status": "accepted", "message": "acceptance passed"}
    (a.state_dir / "155.0.1.1" / "report.json").write_text(json.dumps(accepted))
    (a.state_dir / "157.0.1.1" / "report.json").write_text(json.dumps({**accepted, "version": "157.0.1.1"}))
    install(a.opt_root, "lds-chromium-150.0.1.1", "150.0.1.1")  # an installed build is never removed
    monkeypatch.setattr(ab, "fetch", lambda url: stable(V))
    monkeypatch.setattr(ab, "pins", lambda v: {"CHROMIUM_VERSION": v})  # published: only now is anything removed
    monkeypatch.setattr(ab, "build", fail)
    assert ab.run(a) == 1 and "refused" in capsys.readouterr().err
    # only the newest previous version stays, without its work tree (never reused): an older accepted candidate goes
    # too, LDS never runs a -candidate path
    assert sorted(p.name for p in a.state_dir.iterdir() if p.is_dir()) == ["157.0.1.1"]
    assert not (a.state_dir / "157.0.1.1" / "work").exists() and ab.read_report(a.state_dir / "157.0.1.1")["status"] == "accepted"
    assert sorted(d.name for d in a.opt_root.iterdir()) == ["lds-chromium-150.0.1.1", "lds-chromium-157.0.1.1-candidate"]
    # the candidate goes to --opt-root, maybe another filesystem: its free space is checked too
    a.min_free_gb = 1
    full = {a.opt_root: 0}
    monkeypatch.setattr(ab.shutil, "disk_usage", lambda p: SimpleNamespace(free=full.get(p, 2**50)))
    assert ab.run(a) == 1 and f"0.0 GiB free in {a.opt_root}" in capsys.readouterr().err


def test_a_release_whose_tarball_is_not_published_yet_waits_for_the_next_run(tmp_path, monkeypatch, capsys):
    a = make_args(tmp_path)
    url = f"{ab.TARBALLS}chromium-{V}-lite.tar.xz.hashes"
    for v in ("155.0.1.1", "156.0.1.1"):  # nothing to build yet: the previous work trees and candidates stay
        (a.state_dir / v / "work").mkdir(parents=True)
        install(a.opt_root, f"lds-chromium-{v}-candidate", v)

    def missing(version):
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    monkeypatch.setattr(ab, "fetch", lambda _url: stable(V))
    monkeypatch.setattr(ab, "pins", missing)
    monkeypatch.setattr(ab, "build", fail)
    assert ab.run(a) == 0 and f"{url} is not published yet" in capsys.readouterr().err
    assert not (a.state_dir / V).exists() and (a.state_dir / "155.0.1.1" / "work").is_dir()
    assert len(list(a.opt_root.glob("*-candidate"))) == 2


def test_a_manual_build_running_makes_the_run_wait_for_the_next_one(tmp_path, monkeypatch, capsys, build_lock):
    """build.sh holds a host-wide lock (a manual build and the timer never build at once): exit 75, the run reports
    nothing new and exits 0."""
    import fcntl

    a = make_args(tmp_path)
    monkeypatch.setattr(ab, "fetch", lambda url: stable(V))
    monkeypatch.setattr(ab, "pins", lambda v: {"CHROMIUM_VERSION": v, "TARBALL": f"chromium-{v}-lite.tar.xz"})
    with build_lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert ab.run(a) == 0
    assert "another build.sh is running on this host: next run" in capsys.readouterr().err
    assert "another build.sh is running" in (a.state_dir / V / "build.log").read_text()
    assert not (a.state_dir / V / "report.json").exists()  # never left "building"
    assert not (a.state_dir / V / "work").exists() and not list(tmp_path.rglob("downloads.*"))


def test_an_interrupted_run_is_reported_as_such(tmp_path, monkeypatch):
    # SIGTERM (unit stop, TimeoutStartSec, reboot) arrives as SystemExit from main's handler: never left "building"
    a = make_args(tmp_path)
    monkeypatch.setattr(ab, "fetch", lambda url: stable(V))
    monkeypatch.setattr(ab, "pins", lambda v: {"CHROMIUM_VERSION": v})

    def killed(*_a):
        raise SystemExit(143)

    monkeypatch.setattr(ab, "build", killed)
    with pytest.raises(SystemExit):
        ab.run(a)
    report = json.loads((a.state_dir / V / "report.json").read_text())
    assert report["status"] == "build_failed" and report["message"].startswith("interrupted") and report["finished_at"]


def test_a_patch_that_needs_fuzz_stops_the_run_as_rebase_needed(tmp_path, monkeypatch, capsys):
    a = make_args(tmp_path)
    src = a.state_dir / V / "work" / f"chromium-{V}"
    tiny_tree(src)
    plain = tmp_path / "plain"  # the fixture applies with patch's default fuzz: build.sh must refuse it
    plain.mkdir()
    (plain / "b.txt").write_text(B_TXT)
    assert subprocess.run(["patch", "-p1", "--dry-run", "-s"], input=FUZZY_PATCH, text=True, cwd=plain).returncode == 0
    monkeypatch.setattr(ab, "fetch", lambda url: stable(V))
    monkeypatch.setattr(ab, "pins", lambda v: {"CHROMIUM_VERSION": v, "TARBALL": f"chromium-{v}-lite.tar.xz"})
    assert ab.run(a) == 1
    report = json.loads((a.state_dir / V / "report.json").read_text())
    assert report["status"] == "rebase_needed" and report["message"] == "rebase needed: 0002-fuzzy.patch"
    assert report["finished_at"] and report["inputs"] == ab.inputs(a.repo)
    assert "rebase needed: 0002-fuzzy.patch" in (a.state_dir / V / "summary.txt").read_text()
    assert (src / "a.txt").read_text() == "one\nTWO\nthree\n" and (src / "b.txt").read_text() == B_TXT
    assert "0001-ok.patch" in (src / ".lds-patches").read_text() and "0002" not in (src / ".lds-patches").read_text()
    assert not (a.opt_root / f"lds-chromium-{V}-candidate").exists()
    # rerun with the same patches: not built again, still reported
    monkeypatch.setattr(ab, "build", fail)
    assert ab.run(a) == 1 and "done before" in capsys.readouterr().err
    status, message, hint = discovery.candidate_check(discovery.latest_candidate(a.state_dir))
    assert status == "warning" and "rebase_needed: rebase needed: 0002-fuzzy.patch" in message and "rebase" in hint


def test_acceptance_runs_the_native_files_of_a_copy_as_the_test_user(tmp_path, monkeypatch):
    a = make_args(tmp_path)
    for f in ("tests/integration/test_native_a.py", "tests/integration/test_other.py", "backend/lds/__init__.py",
              ".git/HEAD"):  # fmt: skip
        (a.repo / f).parent.mkdir(parents=True, exist_ok=True)
        (a.repo / f).write_text("")
    vdir = a.state_dir / V
    vdir.mkdir()
    cand = install(a.opt_root, f"lds-chromium-{V}-candidate", V)
    calls, lds_file, extra = [], {}, {"x": ""}
    monkeypatch.setattr(ab, "apparmor", lambda chrome, remove=False: calls.append(("apparmor", chrome)))

    def as_user(args, cmd, cwd, env, **kw):
        calls.append((cmd, cwd, env))
        if cmd[0] == "-c":
            return SimpleNamespace(stdout=lds_file.get("path", f"{cwd}/backend/lds/__init__.py") + "\n", stderr="")
        assert sorted(p.name for p in cwd.iterdir()) == ["backend", "native", "tests"]  # no .git
        junit = Path(next(c for c in cmd if c.startswith("--junitxml=")).split("=", 1)[1])
        if extra["x"] == "symlink":  # the test user owns the directory: root reads no link it put there
            junit.symlink_to(a.repo / ".git/HEAD")
        else:
            junit.write_text(JUNIT.format(extra=extra["x"]))
        return SimpleNamespace(returncode=1 if "<failure" in extra["x"] or extra["x"] == "symlink" else 0)

    monkeypatch.setattr(ab, "as_user", as_user)
    status, message, counts = ab.acceptance(a, vdir, cand)
    assert status == "accepted" and message.startswith("acceptance passed: 1 passed, 0 skipped") and counts["passed"]
    assert calls[0] == ("apparmor", cand / "chrome")
    cmd, cwd, env = calls[2]
    assert cmd[:4] == ["-m", "pytest", "-p", "no:cacheprovider"] and cmd[-1] == "tests/integration/test_native_a.py"
    assert "tests/integration/test_other.py" not in cmd
    assert env["LDS_NATIVE_CHROME"] == env["LDS_CHROMIUM"] == str(cand / "chrome")
    assert env["PYTHONPATH"] == f"{cwd}/backend" and not cwd.exists()  # the copy is removed afterwards
    assert (vdir / "junit.xml").is_file()

    extra["x"] = SKIPPED  # pytest exits 0, but a native test that did not run is not a pass
    status, message, counts = ab.acceptance(a, vdir, cand)
    assert status == "acceptance_failed" and "skipped tests" in message and "1 skipped" in message
    assert counts["skips"] == ["tests.integration.test_native_a::test_skip"]

    extra["x"] = '<testcase classname="tests.integration.test_native_a" name="test_bad"><failure/></testcase>'
    status, message, counts = ab.acceptance(a, vdir, cand)
    assert status == "acceptance_failed" and counts["failures"] == ["tests.integration.test_native_a::test_bad"]

    extra["x"] = "symlink"
    status, message, _ = ab.acceptance(a, vdir, cand)
    assert status == "acceptance_failed" and "wrote no results" in message

    def parser_fails(chrome, remove=False):  # e.g. an AppArmor without abi/4.0
        raise subprocess.CalledProcessError(1, ["apparmor_parser", "-r"])

    monkeypatch.setattr(ab, "apparmor", parser_fails)
    status, message, _ = ab.acceptance(a, vdir, cand)
    assert status == "acceptance_failed" and message == f"apparmor_parser failed for {cand / 'chrome'}: exit 1"
    monkeypatch.setattr(ab, "apparmor", lambda chrome, remove=False: None)

    lds_file["path"] = "/srv/lds-checkout/backend/lds/__init__.py"  # the venv's own checkout, not the copy
    status, message, _ = ab.acceptance(a, vdir, cand)
    assert status == "acceptance_failed" and "/srv/lds-checkout/backend" in message

    (cand / "chrome").write_bytes(b"\x7fELF swapped")
    status, message, _ = ab.acceptance(a, vdir, cand)
    assert status == "acceptance_failed" and "does not name the SHA-256" in message


async def test_an_accepted_candidate_is_reported_but_never_discovered(tmp_path, monkeypatch, container, capsys):
    a = make_args(tmp_path)
    monkeypatch.setattr(ab, "fetch", lambda url: stable(V))
    monkeypatch.setattr(ab, "pins", lambda v: {"CHROMIUM_VERSION": v})

    def build(args, vdir, candidate):
        install(candidate.parent, candidate.name, V)
        return "built", "built"

    counts = {"passed": 5, "failed": 0, "errors": 0, "skipped": 1, "failures": []}
    monkeypatch.setattr(ab, "build", build)
    monkeypatch.setattr(ab, "acceptance", lambda *_: ("accepted", "acceptance passed: 5 passed", counts))
    assert ab.run(a) == 0
    cand = a.opt_root / f"lds-chromium-{V}-candidate"
    report = json.loads((a.state_dir / V / "report.json").read_text())
    assert report["status"] == "accepted" and report["acceptance"] == counts
    assert report["chrome_sha256"] == ab.sha256(cand / "chrome") and report["candidate"] == str(cand)
    assert report["chrome_sha256"] in (a.state_dir / V / "summary.txt").read_text()
    monkeypatch.setattr(ab, "build", fail)  # idempotent: the same inputs are not built again
    assert ab.run(a) == 0 and "done before" in capsys.readouterr().err

    # LDS: shown by doctor and capabilities, never discovered (the switch is the mv out of the -candidate name)
    install(a.opt_root, "lds-chromium-157.0.8103.78-next", "157.0.8103.78")
    assert [f.path.parent.name for f in discovery.candidate_paths(opt=a.opt_root)] == ["lds-chromium-157.0.8103.78-next"]
    container.settings.autobuild_state_dir = a.state_dir

    async def no_builds():  # not this host's /opt builds: one of them may be V itself, so nothing would be left to switch
        return []

    monkeypatch.setattr(container.browsers, "list_builds", no_builds)
    caps = {c["feature"]: c for c in (await capability_report(container))["capabilities"]}
    cap = caps["browser.engine_candidate"]
    assert cap["status"] == "AVAILABLE" and "switched by hand" in cap["backend"] and cap["acceptance"] == counts
    doctor = await container.extras["diagnostics"].doctor()
    check = next(c for c in doctor["checks"] if c["name"] == "chromium_candidate")
    assert check["status"] == "ok" and V in check["message"] and "README.md" in check["hint"]
    # the manual switch (README, Autobuild step 3): nothing left to switch, so no candidate row or check
    cand.rename(a.opt_root / f"lds-chromium-{V}")
    assert discovery.latest_candidate(a.state_dir) is None
    assert "browser.engine_candidate" not in {c["feature"] for c in (await capability_report(container))["capabilities"]}
    doctor = await container.extras["diagnostics"].doctor()
    assert "chromium_candidate" not in {c["name"] for c in doctor["checks"]}
    container.settings.autobuild_state_dir = tmp_path / "none"  # no autobuild: no row
    assert "browser.engine_candidate" not in {c["feature"] for c in (await capability_report(container))["capabilities"]}


def test_lds_reads_only_well_formed_reports(tmp_path):
    for v, body in (
        ("157.0.1.1", {"version": "157.0.1.1", "status": "accepted", "message": "ok"}),
        ("159.0.1.1", {"version": "159.0.1.1", "status": "switched", "message": "?"}),  # unknown status
        ("160.0.1.1", {"version": "160.0.1.1; x", "status": "accepted", "message": "?"}),
        ("158.0.1.1", {"version": "158.0.1.1", "status": "building", "message": "build.sh running"}),
    ):
        (tmp_path / v).mkdir()
        (tmp_path / v / "report.json").write_text(json.dumps(body))
    (tmp_path / "161.0.1.1").mkdir()
    (tmp_path / "161.0.1.1" / "report.json").write_text("{not json")
    report = discovery.latest_candidate(tmp_path)
    assert report["version"] == "158.0.1.1" and discovery.candidate_check(report)[0] == "ok"
    assert discovery.latest_candidate(tmp_path / "missing") is None
    # that version built by hand (or a candidate copied, not moved) and verified: nothing left to switch
    ok = {"chromium_version": "158.0.1.1", "patches": []}  # lds_patch_info of a verified build
    unverified = {**ok, "unverified": "its lds-build.json says another SHA-256"}
    assert discovery.latest_candidate(tmp_path, [None, unverified])["version"] == "158.0.1.1"  # LDS runs neither
    assert discovery.latest_candidate(tmp_path, [{**ok, "chromium_version": "157.0.9.9"}])["version"] == "158.0.1.1"
    assert discovery.latest_candidate(tmp_path, [None, ok]) is None
    assert discovery.latest_candidate(tmp_path, [{**ok, "chromium_version": "159.0.0.1"}]) is None
    # a run killed without its SIGTERM handler (SIGKILL, power loss) leaves "building": past the unit's limit, a warning
    old = (datetime.now(UTC) - timedelta(hours=37)).strftime("%Y-%m-%dT%H:%M:%SZ")
    status, message, hint = discovery.candidate_check({**report, "started_at": old})
    assert status == "warning" and "interrupted?" in message and "journalctl" in hint
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert discovery.candidate_check({**report, "started_at": recent})[0] == "ok"


def test_the_cli_doctor_shows_the_candidate(tmp_path, settings, monkeypatch, capsys):
    from lds.cli.main import cmd_doctor

    (tmp_path / "ab" / V).mkdir(parents=True)
    report = {"version": V, "status": "rebase_needed", "message": "rebase needed: 0007-lds-farbling.patch",
              "candidate": f"/opt/lds-chromium-{V}-candidate"}  # fmt: skip
    (tmp_path / "ab" / V / "report.json").write_text(json.dumps(report))
    settings.autobuild_state_dir = tmp_path / "ab"
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(discovery, "candidate_paths", lambda extra=None, opt=None: [])
    cmd_doctor(Namespace(), settings)
    out = capsys.readouterr().out
    assert f"candidate     WARNING  {V} in /opt/lds-chromium-{V}-candidate: rebase_needed: rebase needed: 0007" in out
    assert "hint: rebase the patch" in out


def test_exit_75_from_another_command_of_build_sh_is_a_failure_not_busy(tmp_path):
    # build.sh runs with set -e: only its lock message makes exit 75 "busy"; anything else is a real failure
    a = make_args(tmp_path)
    (a.repo / "native/chromium/build.sh").write_text("echo 'gn: something broke'\nexit 75\n")
    vdir = a.state_dir / V
    vdir.mkdir()
    status, message = ab.build(a, vdir, a.opt_root / f"lds-chromium-{V}-candidate")
    assert status == "build_failed" and "exited with 75: gn: something broke" in message


def test_an_overloaded_server_is_asked_again_and_a_missing_file_is_not(monkeypatch, capsys):
    answers = [urllib.error.HTTPError("u", 503, "busy", {}, None), urllib.error.URLError("reset"), b"ok"]

    class Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return self.body

    def urlopen(_req, timeout):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return Resp(a)

    slept = []
    monkeypatch.setattr(ab.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ab.time, "sleep", slept.append)
    assert ab.fetch("https://x/", waits=(1, 2, 3)) == "ok"
    assert slept == [1, 2]
    out = capsys.readouterr()  # native/stable.py's stdout is what build.sh evaluates: retries go to stderr
    assert out.out == "" and out.err.count("again in") == 2, out
    answers[:] = [urllib.error.HTTPError("u", 404, "missing", {}, None)]
    with pytest.raises(urllib.error.HTTPError):
        ab.fetch("https://x/", waits=(1,))
    answers[:] = [urllib.error.HTTPError("u", 503, "busy", {}, None)] * 2
    with pytest.raises(urllib.error.HTTPError):
        ab.fetch("https://x/", waits=(1,))
