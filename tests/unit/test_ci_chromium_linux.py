"""Security and correctness checks for the Linux Chromium GitHub Actions workflow, composite action and stage script."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/chromium-linux.yml"
ACTION = REPO / ".github/actions/chromium-stage/action.yml"
STAGE_SCRIPT = REPO / ".github/scripts/chromium-stage.sh"
README = REPO / "native/chromium/README.md"

PINNED_ACTION = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+@[0-9a-f]{40}$")


def _load(path: Path) -> dict:
    # PyYAML 1.1 loads bare `on:` as boolean True
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _all_steps(wf: dict, action: dict) -> list[tuple[str, dict]]:
    out = [(f"workflow:{name}", step) for name, job in wf["jobs"].items() for step in job.get("steps", [])]
    out += [("action:chromium-stage", step) for step in action["runs"]["steps"]]
    return out


def test_workflow_and_action_security_invariants():
    wf, action = _load(WORKFLOW), _load(ACTION)

    # Least-privilege token permissions at workflow level. Only the release job may write, only on main and only after
    # the tests passed; it builds and installs nothing, and the token reaches no step but the one that publishes.
    assert wf["permissions"] == {"contents": "read"}
    assert [name for name, job in wf["jobs"].items() if "permissions" in job] == ["release"]
    release = wf["jobs"]["release"]
    assert release["permissions"] == {"contents": "write"} and "test" in release["needs"]
    assert "needs.test.result == 'success'" in release["if"] and "github.ref == 'refs/heads/main'" in release["if"]
    assert [step.get("run") or step["uses"].partition("@")[0] for step in release["steps"]] == [
        "actions/checkout",
        "actions/download-artifact",
        '.github/scripts/release.sh "$RUNNER_TEMP/pkg" "$LDS_BUILD_KEY"',
    ]
    assert release["steps"][0]["with"] == {"persist-credentials": False}
    with_token = [
        where for where, step in _all_steps(wf, action) if "github.token" in str(step) or "secrets." in str(step)
    ]
    assert with_token == ["workflow:release"]

    # Triggers: no fork-reachable write/secret triggers.
    triggers = wf.get("on") or wf.get(True)
    assert set(triggers) == {"workflow_dispatch", "push"}
    assert triggers["push"]["branches"] == ["main", "ci/**"]

    # Every third-party action is pinned to an immutable 40-hex commit SHA; no run: script embeds ${{ ... }}.
    for where, step in _all_steps(wf, action):
        uses = step.get("uses")
        if uses and not uses.startswith("./"):
            assert PINNED_ACTION.fullmatch(uses), f"{where}: unpinned action {uses!r}"
        if "run" in step:
            assert "${{" not in step["run"], f"{where}: expression injection in run: {step['run']!r}"
        # download-artifact must stay scoped to the current run (no run-id / github-token).
        if uses and uses.startswith("actions/download-artifact@"):
            opts = step.get("with") or {}
            assert "run-id" not in opts and "github-token" not in opts, (where, opts)

    # Ninja download is verified against a 64-hex SHA-256.
    ninja_step = next(s for s in action["runs"]["steps"] if s.get("name") == "Pin Ninja")
    assert re.search(r'echo "[0-9a-f]{64}  \$RUNNER_TEMP/ninja\.zip" \| sha256sum -c -', ninja_step["run"])


def test_workflow_and_action_correctness_and_docs():
    wf, action = _load(WORKFLOW), _load(ACTION)

    # The test job runs only when no stage failed/cancelled and at least one stage reported completed.
    test_job = wf["jobs"]["test"]
    cond = test_job["if"]
    assert "!cancelled()" in cond
    assert "!contains(needs.*.result, 'failure')" in cond
    assert "!contains(needs.*.result, 'cancelled')" in cond
    for n in range(1, 7):
        assert f"needs.stage-{n}.outputs.status == 'completed'" in cond

    # A finished build of the same inputs is taken from the cache, which other branches cannot write for main: the
    # stages are skipped, the tests are not. What is saved is what is looked up (the paths are part of the cache's key).
    check = wf["jobs"]["check"]
    look = next(s for s in check["steps"] if s.get("uses", "").startswith("actions/cache/restore@"))
    keep = next(s for s in action["runs"]["steps"] if s.get("uses", "").startswith("actions/cache/save@"))
    assert look["with"] == keep["with"] and "restore-keys" not in look["with"]
    assert check["outputs"]["built"] == "${{ steps.cache.outputs.cache-hit }}" and look["id"] == "cache"
    assert wf["jobs"]["stage-1"]["if"] == "needs.check.outputs.built != 'true'"
    assert "check" in test_job["needs"] and "needs.check.outputs.built == 'true'" in cond
    assert keep["continue-on-error"] is True  # hours of building do not depend on the cache service
    assert wf["concurrency"]["cancel-in-progress"] is False

    # Unpack installs into /opt (where LDS discovery looks), sets both env vars, and avoids cat | head SIGPIPE.
    unpack = next(s["run"] for s in test_job["steps"] if s.get("name") == "Unpack")
    assert "-C /opt" in unpack
    assert "LDS_NATIVE_CHROME=" in unpack and "LDS_CHROMIUM=" in unpack
    assert "cat " not in unpack and "head -c 2000 " in unpack

    # Smoke test captures --dump-dom before grep -q (no SIGPIPE race under pipefail).
    smoke = next(s["run"] for s in test_job["steps"] if s.get("name") == "Smoke test")
    assert "| grep -q" not in smoke and "grep -q '<p id=\"x\">ok</p>'" in smoke

    # Both check and test run apt-get update before apt-get install; test installs open fonts and lets LDS run Xvfb.
    check_run = next(s["run"] for s in wf["jobs"]["check"]["steps"] if "run" in s)
    assert "apt-get update" in check_run and check_run.index("apt-get update") < check_run.index("apt-get install")
    test_run = next(s["run"] for s in test_job["steps"] if s.get("name") == "Chromium tests")
    assert "apt-get update" in test_run and test_run.index("apt-get update") < test_run.index("apt-get install")
    for pkg in (
        "xvfb",
        "pulseaudio",
        "ffmpeg",
        "xdotool",
        "fontconfig",
        "fonts-dejavu-core",
        "fonts-liberation",
        "fonts-noto-core",
        "fonts-noto-color-emoji",
    ):  # the Device Lab, audio, camera, video and wheel tests skip or fail without them
        assert pkg in test_run
    # the tests that open the UI, a shared tab or the capture page need the built web interface
    names = [s.get("name", "") for s in test_job["steps"]]
    web = next(i for i, name in enumerate(names) if name.startswith("Web interface"))
    assert web < names.index("Chromium tests") and "npm run build" in test_job["steps"][web]["run"]
    assert "xvfb-run" not in test_run
    # speeds mean nothing on a shared runner; a failure is reported in annotations and still fails the job
    assert '-m "chromium and not timing"' in test_run and test_run.rstrip().endswith('exit "$rc"')

    # Intermediate build tree has at least 2 days retention and overwrites the prior stage's artifact.
    save = next(s for s in action["runs"]["steps"] if s.get("name") == "Save the build tree")
    assert save["with"]["retention-days"] >= 2 and save["with"]["overwrite"] is True

    # Stage script keeps a canonical /lds-work path via bind mount when /mnt has more space.
    script = STAGE_SCRIPT.read_text(encoding="utf-8")
    assert 'WORK="/lds-work"' in script and 'mount --bind "$BIG/lds-work-data" "$WORK"' in script

    # README documents verifying SHA256SUMS and unpacking into /opt (not /opt/lds-chromium-<version>).
    readme = README.read_text(encoding="utf-8")
    assert "sha256sum -c SHA256SUMS" in readme and "-C /opt" in readme


def _report(log: Path) -> list[str]:
    script = REPO / ".github/scripts/report-tests.sh"
    return subprocess.run([script, log, "1"], capture_output=True, text=True, check=True).stdout.splitlines()


def test_failed_tests_are_reported_as_annotations(tmp_path):
    log = tmp_path / "tests.log"
    log.write_text(
        ".F.\n=========== FAILURES ===========\n______ test_a[x] ______\n\n>       assert 1 == 2\n"
        "E       assert 1 == 2 ::warning::100%\n\ntests/integration/test_x.py:7: AssertionError\n"
        "=========== short test summary info ===========\nFAILED tests/integration/test_x.py::test_a[x] - assert 1 == 2\n"
        "1 failed, 2 passed in 3.00s\n"
    )
    out = _report(log)
    assert len(out) == 2 and all(line.startswith("::error::") for line in out)  # nothing from the log is a command
    assert "FAILED test_x.py::test_a[x]" in out[0] and "1 failed, 2 passed" in out[0]
    assert "test_a[x]%0AE " in out[1] and "100%25" in out[1] and "test_x.py:7: AssertionError" in out[1]


def test_the_report_names_every_failed_test_and_each_error_once(tmp_path):
    names = [f"test_the_layers_of_the_hardware[avc1.42001f-L1T2-layers{i}-macos]" for i in range(60)]
    place = "tests/integration/test_native_hardware_video.py"
    log = tmp_path / "tests.log"
    log.write_text(
        "=========== FAILURES ===========\n"
        + "".join(f"____ {n} ____\n\nE   FileNotFoundError: 'ffmpeg'\n\n{place}:86: FileNotFoundError\n" for n in names)
        + "____ test_other ____\n\nE   assert 503 == 200\n\ntests/integration/test_live_share.py:87: AssertionError\n"
        + "=========== short test summary info ===========\n"
        + "".join(f"FAILED {place}::{n} - FileNotFoundError: 'ffmpeg'\n" for n in names)
        + "FAILED tests/integration/test_live_share.py::test_other - assert 503 == 200\n"
        + "=== 61 failed, 600 passed in 1800.00s (0:30:00) ===\n"
    )
    out = _report(log)
    assert all(len(line) < 4096 for line in out) and len(out) <= 9  # what GitHub shows of a step
    listed = "".join(line for line in out if "tests failed (exit 1)" in line)
    assert "61 failed, 600 passed" in listed and all(n in listed for n in [*names, "test_other"])
    errors = [line for line in out if "tests failed (exit 1)" not in line]
    assert len(errors) == 2 and "ffmpeg" in errors[0] and "503 == 200" in errors[1]


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *ident, *args], cwd=repo, check=True, capture_output=True)


def test_the_build_key_follows_the_inputs_of_the_build_only(tmp_path):
    for name in (
        ".github/scripts/chromium-stage.sh",
        ".github/actions/chromium-stage/action.yml",
        "native/ninja.sh",
        "native/preflight.py",
        "native/chromium/VERSION",
        "native/chromium/args.gn",
        "native/chromium/build.sh",
        "native/chromium/tools/hyphenation.py",
        "native/chromium/patches/0001-a.patch",
        "native/chromium/README.md",
        "native/chromium/win/build.cmd",
        "backend/lds/app.py",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    script = tmp_path / ".github/scripts/build-key.sh"
    shutil.copy2(REPO / ".github/scripts/build-key.sh", script)
    _git(tmp_path, "init", "-q")

    def key() -> str:
        _git(tmp_path, "add", "-A")
        return subprocess.run([script], cwd="/", capture_output=True, text=True, check=True).stdout.strip()

    first = key()
    assert re.fullmatch(r"[0-9a-f]{10}", first)
    for name in ("native/chromium/README.md", "native/chromium/win/build.cmd", "backend/lds/app.py"):
        (tmp_path / name).write_text("changed")
        assert key() == first, name
    seen = {first}
    for name in (
        "native/chromium/patches/0001-a.patch",
        "native/chromium/VERSION",
        "native/chromium/args.gn",
        "native/chromium/build.sh",
        "native/chromium/tools/hyphenation.py",
        "native/ninja.sh",
        ".github/scripts/chromium-stage.sh",
        ".github/actions/chromium-stage/action.yml",
    ):
        (tmp_path / name).write_text("changed")
        assert key() not in seen, name
        seen.add(key())


NOTICES = ("CREDITS.html", "LICENSE", "THIRD_PARTY_NOTICES.md")


def _release(tmp_path: Path, *, files=NOTICES, published="", key="0123456789", spoil=False):
    """release.sh on a small package, with a gh that records its arguments and knows the release `published`."""
    top = tmp_path / "src/lds-chromium-159.0.0.1"
    top.mkdir(parents=True)
    for name in ("chrome", *files):
        (top / name).write_text(name)
    pkg = tmp_path / "temp/pkg"
    pkg.mkdir(parents=True)
    name = "lds-chromium-159.0.0.1-linux-x64.tar.xz"
    subprocess.run(["tar", "-C", top.parent, "-cJf", pkg / name, top.name], check=True)
    subprocess.run(f"sha256sum {name} > SHA256SUMS", shell=True, cwd=pkg, check=True)
    if spoil:
        (pkg / name).write_bytes(b"other")
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir()
    gh.write_text(
        '#!/bin/sh\necho "$@" >> "$GH_LOG"\n[ "$2" != view ] || [ "$3" = "$GH_PUBLISHED" ] || exit 1\n'
        '[ "$2" != create ] || cp ../notes.md "$GH_LOG.notes"\n'
    )
    gh.chmod(0o755)
    log = tmp_path / "gh.log"
    log.touch()
    env = {
        **os.environ,
        "PATH": f"{gh.parent}:{os.environ['PATH']}",
        "GH_LOG": str(log),
        "GH_PUBLISHED": published,
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "c" * 40,
    }
    r = subprocess.run([REPO / ".github/scripts/release.sh", pkg, key], env=env, capture_output=True, text=True)
    return r, [line for line in log.read_text().splitlines() if line.startswith("release create")], log


def test_a_tested_build_is_released_once(tmp_path):
    r, created, log = _release(tmp_path / "new")
    assert r.returncode == 0, r.stderr
    assert len(created) == 1 and created[0].startswith(
        "release create chromium-159.0.0.1-0123456789 lds-chromium-159.0.0.1-linux-x64.tar.xz SHA256SUMS --repo o/r "
        f"--target {'c' * 40} "
    )
    notes = log.with_name("gh.log.notes").read_text()
    assert "sudo tar --no-same-owner -xJf lds-chromium-159.0.0.1-linux-x64.tar.xz -C /opt" in notes
    assert f"o/r/tree/{'c' * 40}/native/chromium" in notes and "`CREDITS.html`" in notes

    r, created, _ = _release(tmp_path / "again", published="chromium-159.0.0.1-0123456789")
    assert r.returncode == 0 and created == [] and "already published" in r.stdout


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"files": NOTICES[1:]}, "the package has no CREDITS.html"),
        ({"files": NOTICES[:2]}, "the package has no THIRD_PARTY_NOTICES.md"),
        ({"spoil": True}, "FAILED"),
        ({"key": "x; id"}, "invalid build key"),
    ],
)
def test_a_damaged_or_incomplete_package_is_not_released(tmp_path, change, says):
    r, created, _ = _release(tmp_path, **change)
    assert r.returncode != 0 and created == [] and says in r.stdout


# ---- behavioral dry-runs of .github/scripts/chromium-stage.sh -------------------------------------------------------


def _stage_fixture(tmp_path: Path, build_sh_body: str) -> tuple[Path, dict[str, str]]:
    """Copy chromium-stage.sh into a temporary repo layout with a stub native/chromium/build.sh and VERSION."""
    repo = tmp_path / "repo"
    (repo / ".github/scripts").mkdir(parents=True)
    (repo / "native/chromium").mkdir(parents=True)
    script = repo / ".github/scripts/chromium-stage.sh"
    shutil.copy2(STAGE_SCRIPT, script)
    script.chmod(0o755)
    (repo / "native/chromium/VERSION").write_text(
        "CHROMIUM_VERSION=159.0.0.1\nTARBALL=chromium-159.0.0.1-lite.tar.xz\n", encoding="utf-8"
    )
    (repo / "native/chromium/patches").mkdir()
    (repo / "native/chromium/patches/0001-x.patch").write_text("--- /dev/null\n+++ b/third_party/x/LICENSE\n")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        (repo / name).write_text(name)
    stub = repo / "native/chromium/build.sh"
    stub.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + build_sh_body + "\n", encoding="utf-8")
    stub.chmod(0o755)
    runner_temp = tmp_path / "temp"
    runner_temp.mkdir()
    out_file = tmp_path / "github_output.txt"
    out_file.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_OUTPUT": str(out_file),
        "LDS_STATE_DIR": str(tmp_path / "state"),
        "LDS_WORK_DIR": str(tmp_path / "work"),
        "LDS_SAVE_DIR": str(tmp_path / "save"),
        "LDS_JOB_START": str(int(time.time())),
        "LDS_STAGE_BUDGET": "30",
        "LDS_STAGE_MIN_LEFT": "0",
    }
    return script, env


def _parse_outputs(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux stage script")
def test_stage_script_rejects_invalid_args_and_missing_tree(tmp_path):
    script, env = _stage_fixture(tmp_path, "exit 0")
    for args in (["0", "false"], ["1$(id)", "false"], ["1", "yes"]):
        r = subprocess.run([str(script), *args], env=env, capture_output=True, text=True)
        assert r.returncode == 2, (args, r.stdout, r.stderr)

    # Stage 2 without a saved tree from stage 1 fails fast instead of starting over from scratch.
    r = subprocess.run([str(script), "2", "false"], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "missing previous stage tree" in r.stdout


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux stage script")
def test_stage_script_does_not_mistake_compile_error_or_early_124_for_timeout(tmp_path):
    # Compile failure (exit 1) fails the stage.
    script, env = _stage_fixture(tmp_path, "echo 'clang: error: boom'; exit 1")
    r = subprocess.run([str(script), "1", "false"], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "build.sh exited with 1" in r.stdout
    assert _parse_outputs(Path(env["GITHUB_OUTPUT"])) == {}

    # A child exiting 124 immediately (well before the budget elapsed) is NOT treated as a timeout handoff.
    script2, env2 = _stage_fixture(tmp_path / "early124", "exit 124")
    r2 = subprocess.run([str(script2), "1", "false"], env=env2, capture_output=True, text=True)
    assert r2.returncode == 1 and "not a timeout" in r2.stdout
    assert _parse_outputs(Path(env2["GITHUB_OUTPUT"])) == {}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux stage script")
def test_stage_script_rejects_timeout_before_resumable_ninja_tree(tmp_path):
    # Timeout fires while stuck before patches/GN/Ninja exist: must fail instead of archiving an unusable tree.
    script, env = _stage_fixture(tmp_path, "trap 'exit 130' INT; sleep 10")
    env["LDS_STAGE_BUDGET"] = "2"
    r = subprocess.run([str(script), "1", "false"], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "before Ninja produced a resumable tree" in r.stdout
    assert _parse_outputs(Path(env["GITHUB_OUTPUT"])) == {}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux stage script")
def test_stage_script_hands_off_resumable_tree_and_completes_on_next_stage(tmp_path):
    # Stage 1: build.sh produces a resumable tree and hits the time budget (SIGINT -> timeout exit 124).
    stage1_body = """
WORK="$1"
SRC="$WORK/chromium-159.0.0.1"
mkdir -p "$SRC/out/lds"
touch "$WORK/chromium-159.0.0.1-lite.tar.xz"
echo "deadbeef  0001.patch" > "$SRC/.lds-patches"
echo "build chrome: phony" > "$SRC/out/lds/build.ninja"
echo "# ninja log v6" > "$SRC/out/lds/.ninja_log"
echo "[12/100] CXX obj/a.o"
trap 'echo "ninja: build stopped: interrupted by user."; exit 1' INT
sleep 10
"""
    script, env1 = _stage_fixture(tmp_path, stage1_body)
    env1["LDS_STAGE_BUDGET"] = "2"
    r1 = subprocess.run([str(script), "1", "false"], env=env1, capture_output=True, text=True)
    assert r1.returncode == 0, (r1.stdout, r1.stderr)
    out1 = _parse_outputs(Path(env1["GITHUB_OUTPUT"]))
    assert out1["status"] == "running"
    archive = Path(out1["state"])
    assert archive.is_file()
    assert not (Path(env1["LDS_WORK_DIR"]) / "chromium-159.0.0.1-lite.tar.xz").exists()

    # Final stage hitting timeout must fail instead of handing off.
    env_final = {**env1, "LDS_JOB_START": str(int(time.time())), "GITHUB_OUTPUT": str(tmp_path / "out_final.txt")}
    Path(env_final["GITHUB_OUTPUT"]).write_text("", encoding="utf-8")
    r_final = subprocess.run([str(script), "1", "true"], env=env_final, capture_output=True, text=True)
    assert r_final.returncode == 1 and _parse_outputs(Path(env_final["GITHUB_OUTPUT"])) == {}

    # Stage 2: restore the saved tree into a fresh work dir, verify restored state, install, and pack.
    stage2_body = """
WORK="$1" DEST="$2"
SRC="$WORK/chromium-159.0.0.1"
test -f "$SRC/.lds-patches"
test -f "$SRC/out/lds/build.ninja"
test -s "$SRC/out/lds/.ninja_log"
mkdir -p "$SRC/tools/licenses" "$SRC/third_party/x" "$DEST"
echo 'import sys; open(sys.argv[-1], "w").write("credits " + " ".join(sys.argv[1:4]))' > "$SRC/tools/licenses/licenses.py"
echo "licence of x" > "$SRC/third_party/x/LICENSE"
printf '#!/bin/sh\\necho Chromium 159.0.0.1\\n' > "$DEST/chrome"
chmod 755 "$DEST/chrome"
echo '{"chromium_version":"159.0.0.1","patches":[]}' > "$DEST/lds-build.json"
"""
    script2, env2 = _stage_fixture(tmp_path / "stage2", stage2_body)
    state_dir = Path(env2["LDS_STATE_DIR"])
    state_dir.mkdir(parents=True)
    shutil.copy2(archive, state_dir / "tree.tar.zst")
    r2 = subprocess.run([str(script2), "2", "true"], env=env2, capture_output=True, text=True)
    assert r2.returncode == 0, (r2.stdout, r2.stderr)
    out2 = _parse_outputs(Path(env2["GITHUB_OUTPUT"]))
    assert out2["status"] == "completed"

    # Verify the produced tarball checksum and that its top-level directory is lds-chromium-<version>/ (unpacks into /opt).
    pkg = Path(env2["RUNNER_TEMP"]) / "pkg"
    chk = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=pkg, capture_output=True, text=True)
    assert chk.returncode == 0, (chk.stdout, chk.stderr)
    tar_list = subprocess.run(
        ["tar", "-tJf", "lds-chromium-159.0.0.1-linux-x64.tar.xz"], cwd=pkg, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert "lds-chromium-159.0.0.1/chrome" in tar_list
    assert "lds-chromium-159.0.0.1/lds-build.json" in tar_list

    # The notices of Chromium's components, of the patches and of LDS go with the binary.
    for name in ("CREDITS.html", "LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/third_party/x/LICENSE"):
        assert f"lds-chromium-159.0.0.1/{name}" in tar_list
    assert (pkg / "lds-chromium-159.0.0.1/CREDITS.html").read_text() == "credits credits --target-os linux"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux stage script")
def test_a_build_without_its_notices_is_still_handed_to_the_tests(tmp_path):
    body = 'mkdir -p "$2"; printf "#!/bin/sh\\n" > "$2/chrome"; chmod 755 "$2/chrome"; echo "{}" > "$2/lds-build.json"'
    script, env = _stage_fixture(tmp_path, body)
    r = subprocess.run([str(script), "1", "false"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "notices are incomplete" in r.stdout
    assert _parse_outputs(Path(env["GITHUB_OUTPUT"]))["status"] == "completed"
    assert not (Path(env["RUNNER_TEMP"]) / "pkg/lds-chromium-159.0.0.1/CREDITS.html").exists()
