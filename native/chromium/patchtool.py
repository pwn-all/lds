#!/usr/bin/env python3
"""The LDS Chromium patch series (native/chromium/patches): applying it to a source tree, checking it against pristine
sources and writing it again with exact line numbers. Patches apply in name order, with -p1 and never with fuzz.

  patchtool.py apply SRC                  build.sh's patch stage (below)
  patchtool.py check PRISTINE [--tree T]  the series applies in order to copies of PRISTINE's files (a Chromium source
                                          tree, or just the files the series touches) with no fuzz and no offset; with
                                          T, every touched file then equals T's (a patched build tree) and
                                          T/.lds-patches records exactly the series
  patchtool.py regen PRISTINE OUT [--overrides DIR]
                                          every patch written to OUT as `diff -u` of the state before and after it,
                                          applied in order to copies of PRISTINE's files (offsets allowed, no fuzz):
                                          a rebase. DIR/<patch name>/<path> replaces <path> right after that patch
  patchtool.py blink-features SRC         build.sh's lds-build.json "blink_features": per platform, the Blink runtime
                                          features stable there

apply: SRC/.lds-patches lists the applied patches in order ("sha256  name") and SRC/.lds-patches.d keeps the text of
each. The first applied patch that is not the series' patch at its place (another version, renamed, removed) is
reversed with every later one, from the last, and the series is applied from there: in this tree, without extracting
the sources again. A file whose content ends as it was keeps its mtime, so ninja rebuilds only what changed. A patch
whose context changed stops with "rebase needed: <name>"; one that cannot be reversed, or an applied version whose
text is not kept (a tree patched by hand), stops too, and says what to do. Exit 1 on every stop.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent


class Stop(Exception):
    """A reason the series cannot be applied as asked."""


class Patch(NamedTuple):
    name: str
    text: str

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()

    @property
    def features(self) -> list[str]:
        first = self.text.split("\n", 1)[0]
        return first.removeprefix("LDS-Features:").split() if first.startswith("LDS-Features:") else []


def series(patches: Path | list[Path] = HERE / "patches") -> list[Patch]:
    """The patches of each directory in name order, directory after directory (the Windows build: the series, then
    win/patches)."""
    dirs = patches if isinstance(patches, list) else [patches]
    # the bytes sha256sum sees
    return [Patch(p.name, p.read_bytes().decode()) for d in dirs for p in sorted(d.glob("*.patch"))]


def parse(text: str) -> dict[str, tuple[bool, list[str]]]:
    """{path: (created by this patch, its added lines)} of a unified diff with a/ and b/ prefixes."""
    out: dict[str, tuple[bool, list[str]]] = {}
    lines = text.splitlines()
    added: list[str] = []
    for i, line in enumerate(lines):
        if line.startswith("+++ ") and i and lines[i - 1].startswith("--- "):
            path = line[4:].split("\t")[0].removeprefix("b/")
            added = []
            out[path] = (lines[i - 1].startswith("--- /dev/null"), added)
        elif line.startswith("+") and out:
            added.append(line[1:])
    return out


def hunk_errors(text: str) -> list[str]:
    """Hunks whose line counts disagree with their @@ header (a hand edit `patch` would misread)."""
    errors, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        head = lines[i]
        i += 1
        if not head.startswith("@@ "):
            continue
        old, new = (r.split(",") for r in head.split(" ")[1:3])
        want = [int(old[1]) if len(old) > 1 else 1, int(new[1]) if len(new) > 1 else 1]
        got = [0, 0]
        while i < len(lines) and got != want and (lines[i] == "" or lines[i][:1] in (" ", "-", "+", "\\")):
            c = lines[i][:1] or " "  # GNU patch accepts stripped whitespace on empty context lines
            got[0] += c in " -"
            got[1] += c in " +"
            i += 1
        if got != want:
            errors.append(f"{head}: {got[0]} old and {got[1]} new lines")
    return errors


def run_patch(text: str, cwd: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    """LC_ALL=C: check() reads patch's hunk reports, which are translated in other locales."""
    # bytes in and out: text mode would write CRLF to patch on Windows
    r = subprocess.run(["patch", "-p1", "--fuzz=0", "--no-backup-if-mismatch", *flags], input=text.encode(),
                       capture_output=True, cwd=cwd, env={**os.environ, "LC_ALL": "C"})  # fmt: skip
    return subprocess.CompletedProcess(
        r.args, r.returncode, r.stdout.decode(errors="replace"), r.stderr.decode(errors="replace")
    )


def _read(path: Path) -> str:
    return path.read_bytes().decode()  # UTF-8 and LF on every OS (read_text: the locale's, CRLF on Windows)


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode())


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def apply(src: Path, patches: Path | list[Path] = HERE / "patches") -> None:
    stamp, store = src / ".lds-patches", src / ".lds-patches.d"
    applied = [tuple(ln.split("  ", 1)) for ln in _read(stamp).splitlines() if ln] if stamp.exists() else []
    want = series(patches)
    store.mkdir(exist_ok=True)
    for sha, name in applied:  # a tree patched before .lds-patches.d existed: the series has the applied version
        same = next((p for p in want if p.name == name and p.sha == sha), None)
        if same and _digest(store / name) != sha:
            _write(store / name, same.text)
    k = 0
    while k < min(len(applied), len(want)) and applied[k] == (want[k].sha, want[k].name):
        print(f"already applied: {want[k].name}")
        k += 1
    undo, todo = applied[k:], want[k:]
    for sha, name in undo:
        if _digest(store / name) != sha:
            raise Stop(f"another version of {name} is applied and {store / name} does not hold it: reverse it by hand "
                       f"(patch -p1 -R < old.patch) and delete its line from {stamp}")  # fmt: skip
    touched = {f for _, n in undo for f in parse(_read(store / n))} | {f for p in todo for f in parse(p.text)}
    before = {f: (_digest(src / f), (src / f).stat()) for f in touched if (src / f).is_file()}

    def record() -> None:
        _write(stamp, "".join(f"{sha}  {name}\n" for sha, name in applied))

    try:
        for _sha, name in reversed(undo):
            text = _read(store / name)
            if run_patch(text, src, "-R", "-f", "--dry-run", "-s").returncode:
                raise Stop(f"cannot reverse {name}: the tree was changed by hand; extract it again")
            run_patch(text, src, "-R", "-s").check_returncode()
            applied.pop()
            record()
            (store / name).unlink()
            print(f"reversed: {name}")
        for p in todo:
            if run_patch(p.text, src, "-f", "--dry-run", "-s").returncode:
                raise Stop(f"rebase needed: {p.name} (does not apply cleanly without fuzz)")
            run_patch(p.text, src, "-s").check_returncode()
            applied.append((p.sha, p.name))
            record()
            _write(store / p.name, p.text)
            print(f"applied: {p.name}")
    finally:  # unchanged content, unchanged mtime: ninja does not rebuild it
        for f, (digest, st) in before.items():
            if _digest(src / f) == digest:
                os.utime(src / f, ns=(st.st_atime_ns, st.st_mtime_ns))


def _copy_touched(pristine: Path, work: Path, want: list[Patch]) -> None:
    """The files of `pristine` the series changes (not those it creates) into `work`."""
    made: set[str] = set()
    for p in want:
        for f, (new, _) in parse(p.text).items():
            if new or f in made:
                made.add(f)
                continue
            if not (pristine / f).is_file():
                raise Stop(f"{pristine} has no {f} ({p.name} changes it)")
            (work / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pristine / f, work / f)
            made.add(f)


_HUNK_PROBLEM = re.compile(r"Hunk #\d+ (FAILED|succeeded at \d+ (with fuzz|\(offset))")  # not "checking file *offset*"


def check(pristine: Path, patches: Path | list[Path] = HERE / "patches", tree: Path | None = None) -> list[str]:
    """Problems of the series against pristine sources: hunk counts, a patch that needs fuzz or an offset or fails
    (each patch is first tried with --dry-run --fuzz=0), and with `tree` a touched file that differs from it or a
    .lds-patches that does not record the series."""
    want = series(patches)
    problems = [f"{p.name}: {e}" for p in want for e in hunk_errors(p.text)]
    with tempfile.TemporaryDirectory(prefix="lds-patch-check-") as tmp:
        work = Path(tmp)
        _copy_touched(pristine, work, want)
        for p in want:
            r = run_patch(p.text, work, "-f", "--dry-run")
            said = " ".join(ln for ln in r.stdout.splitlines() if _HUNK_PROBLEM.match(ln))
            if r.returncode or said:
                problems.append(f"{p.name}: {said or r.stdout.strip() or r.stderr.strip()}")
                break
            run_patch(p.text, work, "-s").check_returncode()
        else:
            if tree is not None:
                touched = sorted({f for p in want for f in parse(p.text)})
                problems += [f"{f} differs from {tree / f}" for f in touched if _digest(work / f) != _digest(tree / f)]
                stamp = tree / ".lds-patches"  # a patch applied by hand: the content matches, apply would stop at it
                rec = _read(stamp).splitlines() if stamp.is_file() else []
                if rec != (expect := [f"{p.sha}  {p.name}" for p in want]):
                    first = next(a or b for a, b in itertools.zip_longest(rec, expect) if a != b).split("  ", 1)[-1]
                    problems.append(f"{stamp} does not record the series from {first} on: apply starts there")
    return problems


def regen(
    pristine: Path, out: Path, patches: Path | list[Path] = HERE / "patches", overrides: Path | None = None
) -> None:
    want = series(patches)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lds-patch-regen-") as tmp:
        work, before = Path(tmp) / "work", Path(tmp) / "before"
        work.mkdir()
        _copy_touched(pristine, work, want)
        for p in want:
            cut = p.text.find("\n--- ")
            files = list(parse(p.text))
            ov = overrides / p.name if overrides and (overrides / p.name).is_dir() else None
            if ov:
                files += sorted({x.relative_to(ov).as_posix() for x in ov.rglob("*") if x.is_file()} - set(files))
            shutil.rmtree(before, ignore_errors=True)
            for f in files:
                if not (work / f).exists() and (pristine / f).is_file():  # a file an override adds to this patch
                    (work / f).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(pristine / f, work / f)
                if (work / f).is_file():
                    (before / f).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(work / f, before / f)
            r = run_patch(p.text, work, "-s") if cut >= 0 else None  # no diff yet: a new patch made from overrides
            if r and r.returncode:
                raise Stop(f"{p.name}: {r.stdout}{r.stderr}".strip())
            if ov:
                for f in files:
                    if (ov / f).is_file():
                        (work / f).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(ov / f, work / f)
            body = []
            for f in files:
                old = before / f
                d = subprocess.run(["diff", "-u", "--label", f"a/{f}" if old.exists() else "/dev/null", "--label",
                                    f"b/{f}", str(old) if old.exists() else "/dev/null", str(work / f)],
                                   capture_output=True, text=True)  # fmt: skip
                if d.returncode == 0:
                    print(f"{p.name}: no change in {f}")
                body.append(d.stdout)
            _write(out / p.name, (p.text[: cut + 1] if cut >= 0 else p.text) + "".join(body))


RUNTIME_FEATURES = "third_party/blink/renderer/platform/runtime_enabled_features.json5"
PLATFORMS = ("Android", "ChromeOS", "Linux", "Mac", "Win")  # Chrome's platforms with Blink (json5 status keys)


def blink_features(src: Path) -> dict[str, list[str]]:
    """{platform: sorted names} of the runtime features of SRC's runtime_enabled_features.json5 whose status is
    "stable" there (a dict status names platforms, else "default"): LDS gives a profile its presented platform's set
    with --enable/--disable-blink-features. Those stable everywhere are listed too: the Linux list is the set the API
    plan starts from (Chromium 158 made WebHID and EyeDropperAPI stable on every platform). Read with the tree's own
    json5 parser."""
    sys.path.insert(0, str(src / "third_party/pyjson5/src"))
    import json5  # type: ignore[import-not-found]

    def stable(feature: dict, platform: str) -> bool:
        s = feature.get("status")
        return (s.get(platform, s.get("default", "")) if isinstance(s, dict) else s) == "stable"

    out: dict[str, list[str]] = {p: [] for p in PLATFORMS}
    for feature in json5.loads(_read(src / RUNTIME_FEATURES))["data"]:
        on = [p for p in PLATFORMS if stable(feature, p)]
        if on:
            for p in on:
                out[p].append(feature["name"])
    return {p: sorted(names) for p, names in out.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--patches", type=Path, action="append", help="a series directory, repeated: applied in order")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("apply").add_argument("src", type=Path)
    c = sub.add_parser("check")
    c.add_argument("pristine", type=Path)
    c.add_argument("--tree", type=Path)
    g = sub.add_parser("regen")
    g.add_argument("pristine", type=Path)
    g.add_argument("out", type=Path)
    g.add_argument("--overrides", type=Path)
    sub.add_parser("blink-features").add_argument("src", type=Path)
    a = ap.parse_args()
    a.patches = a.patches or [HERE / "patches"]
    try:
        if a.cmd == "apply":
            apply(a.src, a.patches)
        elif a.cmd == "blink-features":
            print(json.dumps(blink_features(a.src), separators=(",", ":")))
        elif a.cmd == "check":
            problems = check(a.pristine, a.patches, a.tree)
            print("\n".join(problems) or f"{len(series(a.patches))} patches apply without fuzz or offset")
            return 1 if problems else 0
        else:
            regen(a.pristine, a.out, a.patches, a.overrides)
    except Stop as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
