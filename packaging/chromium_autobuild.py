#!/usr/bin/env python3
"""Weekly rebuild of LDS Chromium for a new Stable: it makes a candidate and never switches builds.

    packaging/chromium_autobuild.py [--check-only] [--state-dir DIR] ...     (as root: lds-chromium-autobuild.timer)

Asks Google's version history for the current Linux Stable and compares it with the verified LDS builds in
/opt/lds-chromium-* (lds-build.json names the binary's SHA-256; *-candidate directories do not count). When Stable is
newer, runs native/chromium/build.sh for it (nice, idle I/O, half the cores) into <state>/<version>/work and
/opt/lds-chromium-<version>-candidate, then the native acceptance tests on the candidate as the test user, and writes
<state>/<version>/report.json and summary.txt, which `lds doctor` and capabilities show. LDS never discovers a
*-candidate directory, so nothing uses the candidate until the manual switch, the mv to /opt/lds-chromium-<version>
(native/chromium/README.md, Updates). build.sh takes a host-wide lock: a manual build running means "busy, next run".
Standard library only: runs with the system python3.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
VERSION = re.compile(r"\d+\.\d+\.\d+\.\d+")
STABLE_URL = (
    "https://versionhistory.googleapis.com/v1/chrome/platforms/linux/channels/stable/versions"
    "?order_by=version%20desc&pageSize=10"
)
TARBALLS = "https://commondatastorage.googleapis.com/chromium-browser-official/"
SUFFIX = "-candidate"
ACCEPTANCE = "tests/integration/test_native_*.py"
SWITCH = "the switch is manual (native/chromium/README.md, Updates)"
BUSY = 75  # build.sh: another build.sh holds the host-wide build lock
# googlesource answered one weekly run with 503 and Stable 158 waited a week: a few tries, minutes apart
RETRY_WAITS = (30.0, 120.0, 300.0)
OPT_MIN_FREE_GB = 2.0  # a candidate install is about 0.5 GB; the work tree under --state-dir is the large part


def log(msg: str) -> None:
    """To stderr (the journal keeps both): native/stable.py's stdout is the KEY=VALUE pins build.sh evaluates."""
    print(f"lds-autobuild: {msg}", file=sys.stderr, flush=True)


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def vkey(v: str) -> tuple[int, ...]:
    if not VERSION.fullmatch(v):
        raise ValueError(f"not a Chromium version: {v!r}")
    return tuple(int(x) for x in v.split("."))


def fetch(url: str, waits: tuple[float, ...] = RETRY_WAITS) -> str:
    """The body of `url`; an answer of an overloaded server (5xx, 429) or no answer is tried again after each wait."""
    req = urllib.request.Request(url, headers={"User-Agent": "lds-autobuild"})  # noqa: S310 (fixed https URLs)
    for wait in (*waits, None):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
                return str(r.read().decode())
        except urllib.error.HTTPError as e:  # before URLError, its base class
            if wait is None or (e.code < 500 and e.code != 429):
                raise
            why = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError) as e:
            if wait is None:
                raise
            why = str(e)
        log(f"{url}: {why}, again in {wait:g} s")
        time.sleep(wait)
    raise AssertionError("unreachable")


def parse_stable(body: str) -> str:
    """The highest version in a versionhistory answer."""
    found = [str(v.get("version")) for v in json.loads(body).get("versions", []) if isinstance(v, dict)]
    versions = [v for v in found if VERSION.fullmatch(v)]
    if not versions:
        raise ValueError("no version in the version history answer")
    return max(versions, key=vkey)


def find(pattern: str, text: str, what: str) -> str:
    m = re.search(pattern, text, re.S | re.M)
    if not m:
        raise ValueError(f"{what} not found")
    return m.group(1)


def pins(version: str, get: Any = fetch) -> dict[str, str]:
    """build.sh's VERSION values for `version` from Google's own sources: the tarball's .hashes, the release's DEPS
    (node), Dawn's DEPS (Go) and Go's .sha256. Each value has a strict pattern: bash sources the file."""
    vkey(version)
    tarball = f"chromium-{version}-lite.tar.xz"
    hashes = get(TARBALLS + tarball + ".hashes")  # first: a release's tarball can come some hours after it
    deps = base64.b64decode(
        get(f"https://chromium.googlesource.com/chromium/src/+/refs/tags/{version}/DEPS?format=TEXT")
    )
    deps_text = deps.decode()
    dawn = find(r"'dawn_revision':\s*'([0-9a-f]{40})'", deps_text, "dawn_revision in DEPS")
    dawn_deps = base64.b64decode(get(f"https://dawn.googlesource.com/dawn/+/{dawn}/DEPS?format=TEXT")).decode()
    go = find(r"'dawn_go_version':\s*'version:\d+@(\d+\.\d+(?:\.\d+)?)'", dawn_deps, "dawn_go_version in Dawn's DEPS")
    node = r"'src/third_party/node/linux':.*?'{}':\s*'([0-9a-f]{{{}}})'"
    return {
        "CHROMIUM_VERSION": version,
        "TARBALL": tarball,
        "TARBALL_SHA256": find(rf"^sha256\s+([0-9a-f]{{64}})\s+{re.escape(tarball)}$", hashes, "sha256 in .hashes"),
        "NODE_GCS_OBJECT": find(node.format("object_name", 40), deps_text, "node object_name in DEPS"),
        "NODE_SHA256": find(node.format("sha256sum", 64), deps_text, "node sha256sum in DEPS"),
        "GO_VERSION": go,
        "GO_SHA256": find(
            r"^([0-9a-f]{64})\b", get(f"https://dl.google.com/go/go{go}.linux-amd64.tar.gz.sha256"), "Go"
        ),
    }


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verified_version(d: Path) -> str | None:
    """chromium_version of the build in `d` when its lds-build.json names its chrome's SHA-256 (what LDS runs)."""
    try:
        meta = json.loads((d / "lds-build.json").read_text())
        version = str(meta.get("chromium_version", ""))
        ok = VERSION.fullmatch(version) and str(meta.get("chrome_sha256", "")).lower() == sha256(d / "chrome")
    except (OSError, ValueError, AttributeError):
        return None
    return version if ok else None


def installed(opt: Path) -> list[str]:
    """Versions of the verified LDS builds in opt (candidates excluded, as LDS's discovery excludes them)."""
    return [v for d in sorted(opt.glob("lds-chromium-*")) if not d.name.endswith(SUFFIX) and (v := verified_version(d))]


def lock(state: Path) -> int | None:
    """An exclusive lock on <state>/.lock, held until the process exits; None while another run holds it."""
    import fcntl  # the autobuild runs on Linux; stable.py imports this module on every OS

    fd = os.open(state / ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def inputs(repo: Path) -> dict[str, str]:
    """SHA-256 of what build.sh builds from: a report made from other inputs is redone."""
    here = repo / "native/chromium"
    files = [here / "build.sh", here / "patchtool.py", here / "args.gn", *sorted(here.glob("patches/*.patch"))]
    return {f.name: sha256(f) for f in files}


def read_report(vdir: Path) -> dict[str, Any] | None:
    try:
        report = json.loads((vdir / "report.json").read_text())
    except (OSError, ValueError):
        return None
    return report if isinstance(report, dict) else None


def write_report(vdir: Path, report: dict[str, Any]) -> None:
    """report.json (replaced whole: lds doctor may read it meanwhile) and summary.txt."""
    tmp = vdir / "report.json.tmp"
    tmp.write_text(json.dumps(report, indent=2) + "\n")
    tmp.replace(vdir / "report.json")
    acc = report.get("acceptance") or {}
    lines = [
        f"LDS Chromium {report['version']}: {report['status']} ({report.get('finished_at') or 'running'})",
        report["message"],
        f"candidate: {report['candidate']}"
        + (f" (chrome sha256 {report['chrome_sha256']})" if "chrome_sha256" in report else ""),
        *(f"failed: {t}" for t in acc.get("failures", [])),
        f"logs: {vdir}/build.log" + (f", {vdir}/acceptance.log" if acc else ""),
    ]
    (vdir / "summary.txt").write_text("\n".join(lines) + "\n")


def apparmor(chrome: Path, remove: bool = False) -> None:
    """The userns profile lds-helper's apparmor.allow_userns writes (same name), so the test user's sandbox works on
    Ubuntu 23.10+; nothing on a host without AppArmor."""
    tool = shutil.which("apparmor_parser") or shutil.which("apparmor_parser", path="/usr/sbin:/sbin")
    name = "lds-chromium-" + hashlib.sha256(str(chrome).encode()).hexdigest()[:12]
    dest = Path("/etc/apparmor.d") / name
    if not tool or not dest.parent.is_dir():
        return
    if remove:
        if dest.exists():
            subprocess.run([tool, "-R", str(dest)], check=False)
            dest.unlink()
        return
    dest.write_text(
        f"abi <abi/4.0>,\ninclude <tunables/global>\n\nprofile {name} {chrome} flags=(unconfined) {{\n  userns,\n}}\n"
    )
    subprocess.run([tool, "-r", str(dest)], check=True)


def prune(state: Path, opt: Path, keep: str) -> None:
    """Disk hygiene: only `keep` keeps its work tree (each version builds in a tree of its own, never reused); besides
    `keep`, only the newest other version keeps its candidate, report and logs. Older candidates go even when accepted:
    LDS never runs a -candidate path (the switch is the manual mv to /opt/lds-chromium-<version>)."""
    cands = {d.name.removeprefix("lds-chromium-").removesuffix(SUFFIX): d for d in opt.glob(f"lds-chromium-*{SUFFIX}")}
    versions = {p.name for p in state.iterdir() if p.is_dir()} | set(cands)
    older = sorted((v for v in versions - {keep} if VERSION.fullmatch(v)), key=vkey)
    for v in older[-1:]:
        if (state / v / "work").is_dir():
            log(f"removing the work tree of {v}: its candidate, report and logs stay")
            shutil.rmtree(state / v / "work")
    for v in older[:-1]:
        log(f"removing {v}: only the newest previous candidate, report and logs are kept")
        if (state / v).is_dir():
            shutil.rmtree(state / v)
        if v in cands:
            apparmor(cands[v] / "chrome", remove=True)
            shutil.rmtree(cands[v])


def build(args: argparse.Namespace, vdir: Path, candidate: Path) -> tuple[str, str]:
    """(status, message) of build.sh, run niced with its output in build.log."""
    env = {**os.environ, "LDS_VERSION_FILE": str(vdir / "VERSION"), "JOBS": str(args.jobs)}
    script = args.repo / "native/chromium/build.sh"
    cmd = ["nice", "-n", "19", "ionice", "-c", "3", "bash", str(script), str(vdir / "work"), str(candidate)]
    with (vdir / "build.log").open("w") as out:
        rc = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, env=env, check=False).returncode
    text = (vdir / "build.log").read_text(errors="replace")
    if m := re.search(r"^rebase needed: (\S+)", text, re.M):
        return "rebase_needed", f"rebase needed: {m.group(1)}"
    if rc == BUSY and "another build.sh is running" in text:  # set -e: another command's exit 75 is a failure
        return "busy", "another build.sh is running on this host: next run"
    if rc:
        tail = text.strip().splitlines()[-1:] or [""]
        return "build_failed", f"build.sh exited with {rc}: {tail[0][:300]} (build.log)"
    return "built", "built"


def parse_junit(path: Path) -> dict[str, Any]:
    """Counts and failed test ids of a pytest --junitxml file."""
    out: dict[str, Any] = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failures": [], "skips": []}
    for case in ET.parse(path).getroot().iter("testcase"):  # noqa: S314 (written by our own pytest run)
        kind = next((c.tag for c in case if c.tag in ("failure", "error", "skipped")), "passed")
        out[{"failure": "failed", "error": "errors"}.get(kind, kind)] += 1
        if kind != "passed":
            out["skips" if kind == "skipped" else "failures"].append(f"{case.get('classname')}::{case.get('name')}")
    return out


def as_user(args: argparse.Namespace, cmd: list[str], cwd: Path, env: dict[str, str], **kw: Any) -> Any:
    """`cmd` with the test Python as the test user, in a clean environment."""
    pairs = [f"{k}={v}" for k, v in env.items()]
    return subprocess.run(
        ["runuser", "-u", args.test_user, "--", "env", "-i", *pairs, str(args.test_python), *cmd],
        cwd=cwd,
        check=False,
        **kw,
    )


def acceptance(args: argparse.Namespace, vdir: Path, candidate: Path) -> tuple[str, str, dict[str, Any]]:
    """The native test files of a copy of the repository, as the test user, on the candidate (the Chromium lane of
    docs/DEVELOPMENT.md): (status, message, counts)."""
    chrome = candidate / "chrome"
    if verified_version(candidate) is None:
        return "acceptance_failed", f"{candidate}/lds-build.json does not name the SHA-256 of its chrome", {}
    try:
        apparmor(chrome)
    except subprocess.CalledProcessError as e:  # built: the report says so, not build_failed
        return "acceptance_failed", f"apparmor_parser failed for {chrome}: exit {e.returncode}", {}
    work = Path(tempfile.mkdtemp(prefix="lds-autobuild-"))  # short: pytest's temp dirs hold UNIX sockets
    try:
        src = work / "src"
        skip = shutil.ignore_patterns(".git", ".claude", ".venv", "node_modules", "__pycache__")
        shutil.copytree(args.repo, src, ignore=skip)
        subprocess.run(["chown", "-R", f"{args.test_user}:", str(work)], check=True)
        env = {
            "HOME": str(Path(f"~{args.test_user}").expanduser()),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONPATH": str(src / "backend"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LDS_NATIVE_CHROME": str(chrome),
            "LDS_CHROMIUM": str(chrome),
        }
        where = as_user(args, ["-c", "import lds; print(lds.__file__)"], src, env, capture_output=True, text=True)
        if not str(where.stdout).strip().startswith(f"{src}/backend/"):
            return "acceptance_failed", f"lds imported from {where.stdout.strip() or where.stderr.strip()!r}", {}
        tests = sorted(str(p.relative_to(src)) for p in src.glob(ACCEPTANCE))
        junit = work / "junit.xml"
        pytest = ["-m", "pytest", "-p", "no:cacheprovider", "-q", f"--junitxml={junit}", f"--basetemp={work}/t", *tests]
        with (vdir / "acceptance.log").open("w") as out:
            rc = as_user(args, pytest, src, env, stdout=out, stderr=subprocess.STDOUT).returncode
        try:  # the test user owns this directory: no symlink is followed as root
            fd = os.open(junit, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return "acceptance_failed", f"pytest exited with {rc} and wrote no results (acceptance.log)", {}
        with os.fdopen(fd, "rb") as f:
            (vdir / "junit.xml").write_bytes(f.read())
    finally:
        shutil.rmtree(work)
    counts = parse_junit(vdir / "junit.xml")
    summary = (
        f"{counts['passed']} passed, {counts['skipped']} skipped, {counts['failed']} failed, {counts['errors']} errors"
    )
    if rc == 0 and counts["passed"] and not counts["failed"] and not counts["errors"] and not counts["skipped"]:
        return "accepted", f"acceptance passed: {summary}; {SWITCH}", counts
    # every native test runs on a candidate built with every patch: a skip is an environment problem, not a pass
    why = "skipped tests (each must run on a candidate)" if rc == 0 and counts["skipped"] else f"pytest exit {rc}"
    return "acceptance_failed", f"acceptance failed ({why}): {summary} (acceptance.log)", counts


def run(args: argparse.Namespace) -> int:
    if args.check_only:
        return update(args)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    fd = lock(args.state_dir)
    if fd is None:
        log(f"another run holds {args.state_dir}/.lock: nothing done")
        return 0
    try:
        return update(args)
    finally:
        os.close(fd)


def update(args: argparse.Namespace) -> int:
    stable = parse_stable(fetch(STABLE_URL))
    have = installed(args.opt_root)
    log(f"Stable for Linux {stable} (versionhistory.googleapis.com); verified LDS builds: {', '.join(have) or 'none'}")
    if have and vkey(stable) <= max(vkey(v) for v in have):
        log("no newer version: nothing to build")
        return 0
    vdir = args.state_dir / stable
    old, want = read_report(vdir), inputs(args.repo)
    if old and old.get("inputs") == want and old.get("status") in ("accepted", "rebase_needed"):
        log(f"{stable} done before with these patches: {old.get('message')}")
        return 0 if old["status"] == "accepted" else 1
    if args.check_only:
        log(f"{stable} is newer: a run would build it")
        return 0
    try:
        values = pins(stable)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        log(f"{stable}: {e.filename} is not published yet (404): next run")
        return 0
    prune(args.state_dir, args.opt_root, stable)  # only once there is something to build
    for where, need in ((args.state_dir, args.min_free_gb), (args.opt_root, min(args.min_free_gb, OPT_MIN_FREE_GB))):
        free = shutil.disk_usage(where).free / 2**30
        if free < need:
            log(f"refused: {free:.1f} GiB free in {where}, below {need:g} (--min-free-gb {args.min_free_gb:g})")
            return 1
    vdir.mkdir(exist_ok=True)
    (vdir / "VERSION").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    candidate = args.opt_root / f"lds-chromium-{stable}{SUFFIX}"
    report: dict[str, Any] = {
        "version": stable,
        "status": "building",
        "message": f"build.sh running since {now()}",
        "started_at": now(),
        "finished_at": None,
        "candidate": str(candidate),
        "installed": have,
        "inputs": want,
        "acceptance": None,
    }
    write_report(vdir, report)
    try:
        status, message = build(args, vdir, candidate)
        if status == "busy":  # nothing was built: the report stays as it was
            if old:
                write_report(vdir, old)
            else:
                for f in ("report.json", "summary.txt"):
                    (vdir / f).unlink(missing_ok=True)
            log(f"{stable}: {message}")
            return 0
        if status == "built":
            report["chrome_sha256"] = sha256(candidate / "chrome")
            status, message, report["acceptance"] = acceptance(args, vdir, candidate)
    except BaseException as e:  # the report says so (never left "building"), then the unit fails with the traceback
        why = f"autobuild error: {e}" if isinstance(e, Exception) else "interrupted (SIGTERM, unit timeout or reboot)"
        report.update(status="build_failed", message=why, finished_at=now())
        write_report(vdir, report)
        raise
    report.update(status=status, message=message, finished_at=now())
    write_report(vdir, report)
    log(f"{stable}: {status}: {message}")
    return 0 if status == "accepted" else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build a new Chromium Stable as an LDS candidate (never switched).")
    p.add_argument("--check-only", action="store_true", help="compare Stable with the installed builds, build nothing")
    p.add_argument("--state-dir", type=Path, default=Path("/var/lib/lds-autobuild"))
    p.add_argument("--opt-root", type=Path, default=Path("/opt"), help="where builds and candidates are installed")
    p.add_argument("--repo", type=Path, default=REPO, help="checkout with native/chromium and the tests")
    p.add_argument("--min-free-gb", type=float, default=50, help="refuse to start below this much free space")
    p.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="ninja jobs")
    p.add_argument("--test-user", default="lds", help="runs the acceptance (Chromium's sandbox refuses root)")
    p.add_argument("--test-python", type=Path, help="its venv with .[dev] (default ~TEST_USER/venv/bin/python)")
    args = p.parse_args(argv)
    args.test_python = args.test_python or Path(f"~{args.test_user}").expanduser() / "venv/bin/python"
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))  # a stop or timeout unwinds: report it
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
