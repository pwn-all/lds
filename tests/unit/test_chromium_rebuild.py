"""native/chromium/build.sh and patchtool.py (N4): a changed patch is reversed and re-applied in the same source tree,
never by extracting the sources again; files whose content ends unchanged keep their mtime, so ninja rebuilds only what
the change touched; LDS_CCACHE builds through ccache. Tiny fixture trees, no Chromium."""

import difflib
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("patchtool", REPO / "native/chromium/patchtool.py")
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)

LINES = {f: [f"{f} line {i}\n" for i in range(1, 13)] for f in ("a.txt", "b.txt", "c.txt")}
OLD = 1_000_000_000  # an mtime long ago: a file touched by the run has a newer one


def diff(features: str, changes: dict[str, tuple[list[str], list[str]]]) -> str:
    body = "".join(
        "".join(difflib.unified_diff(old, new, "/dev/null" if not old else f"a/{f}", f"b/{f}"))
        for f, (old, new) in changes.items()
    )
    return f"LDS-Features: {features}\n{body}"


def edit(lines: list[str], i: int, text: str) -> list[str]:
    return [*lines[:i], text, *lines[i + 1 :]]


A1 = edit(LINES["a.txt"], 2, "a line 3 by 0001\n")
A2 = edit(A1, 3, "a line 4 by 0002\n")  # its context is 0001's line: 0002 only applies after 0001
SERIES = {
    "0001-one.patch": diff("one", {"a.txt": (LINES["a.txt"], A1)}),
    "0002-two.patch": diff("two", {"a.txt": (A1, A2), "b.txt": (LINES["b.txt"], edit(LINES["b.txt"], 5, "b by 0002\n"))}),
    "0003-three.patch": diff("three", {"c.txt": (LINES["c.txt"], edit(LINES["c.txt"], 8, "c by 0003\n")),
                                       "new.h": ([], ["// made by 0003\n"])}),
}  # fmt: skip
# 0002 rebased: the same change to a.txt, another one to b.txt
TWO_B = diff("two", {"a.txt": (A1, A2), "b.txt": (LINES["b.txt"], edit(LINES["b.txt"], 7, "b by 0002 v2\n"))})


def tree(root: Path) -> Path:
    root.mkdir(parents=True)
    for f, lines in LINES.items():
        (root / f).write_text("".join(lines), newline="\n")  # as git checks them out: LF, also on Windows
    return root


def write_series(d: Path, patches: dict[str, str]) -> Path:
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for name, text in patches.items():
        (d / name).write_text(text, newline="\n")
    return d


def age(src: Path) -> None:
    for f in src.rglob("*"):
        if f.is_file():
            os.utime(f, (OLD, OLD))


def contents(src: Path) -> dict[str, str]:
    return {f.relative_to(src).as_posix(): f.read_text() for f in src.iterdir() if f.is_file() and f.suffix != ""}


def stamp(src: Path) -> list[str]:
    return (src / ".lds-patches").read_text().splitlines()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture(autouse=True)
def _gnu_patch_and_diff(monkeypatch):
    """patchtool's patch and diff on Windows: Git for Windows' usr\\bin, as win/build.cmd puts it on PATH."""
    git = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "usr" / "bin"
    if sys.platform == "win32" and git.is_dir():
        monkeypatch.setenv("PATH", f"{git}{os.pathsep}{os.environ['PATH']}")


def test_a_changed_patch_is_reversed_with_the_later_ones_and_applied_again_in_place(tmp_path, capsys):
    src, patches = tree(tmp_path / "src"), write_series(tmp_path / "p", SERIES)
    pt.apply(src, patches)
    assert stamp(src) == [f"{sha(t)}  {n}" for n, t in SERIES.items()]
    assert {p.name: p.read_text() for p in (src / ".lds-patches.d").iterdir()} == SERIES
    age(src)
    capsys.readouterr()

    pt.apply(src, write_series(patches, {**SERIES, "0002-two.patch": TWO_B}))
    assert capsys.readouterr().out.split("\n")[:-1] == [
        "already applied: 0001-one.patch", "reversed: 0003-three.patch", "reversed: 0002-two.patch",
        "applied: 0002-two.patch", "applied: 0003-three.patch",
    ]  # fmt: skip
    fresh = tree(tmp_path / "fresh")
    pt.apply(fresh, patches)
    assert contents(src) == contents(fresh)  # the same sources as patching a fresh tree
    assert stamp(src) == stamp(fresh) and (src / ".lds-patches.d/0002-two.patch").read_text() == TWO_B
    # only b.txt changed: a.txt, c.txt and new.h went back and forth but keep their mtime, so ninja leaves them alone
    changed = sorted(f.name for f in src.iterdir() if f.is_file() and f.stat().st_mtime != OLD)
    assert changed == [".lds-patches", "b.txt"]

    age(src)
    pt.apply(src, write_series(patches, {n: t for n, t in SERIES.items() if n != "0003-three.patch"} | {
        "0002-two.patch": TWO_B}))  # fmt: skip
    assert "reversed: 0003-three.patch" in capsys.readouterr().out
    assert not (src / "new.h").exists() and (src / "c.txt").read_text() == "".join(LINES["c.txt"])
    assert not (src / ".lds-patches.d/0003-three.patch").exists() and len(stamp(src)) == 2
    assert sorted(f.name for f in src.iterdir() if f.is_file() and f.stat().st_mtime != OLD) == [
        ".lds-patches",
        "c.txt",
    ]


def test_a_second_series_applies_after_the_first_and_is_reversed_alone(tmp_path, capsys):
    """The Windows build: the LDS series, then win/patches (patchtool --patches A --patches B), in one stamp."""
    src = tree(tmp_path / "src")
    first = write_series(tmp_path / "p", {k: v for k, v in SERIES.items() if k != "0003-three.patch"})
    win = write_series(tmp_path / "win", {"win-0001-three.patch": SERIES["0003-three.patch"]})
    pt.apply(src, [first, win])
    assert [ln.split("  ")[1] for ln in stamp(src)] == ["0001-one.patch", "0002-two.patch", "win-0001-three.patch"]
    capsys.readouterr()
    pt.apply(src, [first])  # without the second series: only its patch goes
    assert capsys.readouterr().out.split("\n")[:-1] == [
        "already applied: 0001-one.patch", "already applied: 0002-two.patch", "reversed: win-0001-three.patch",
    ]  # fmt: skip
    assert not (src / "new.h").exists()


def test_a_patch_that_needs_a_rebase_stops_with_the_tree_recorded_as_it_is(tmp_path):
    src, patches = tree(tmp_path / "src"), write_series(tmp_path / "p", SERIES)
    pt.apply(src, patches)
    stale = SERIES["0002-two.patch"].replace("\n a.txt line 5\n", "\n a.txt line five\n")  # context not in a.txt
    assert stale != SERIES["0002-two.patch"]
    with pytest.raises(pt.Stop, match=r"^rebase needed: 0002-two\.patch "):
        pt.apply(src, write_series(patches, {**SERIES, "0002-two.patch": stale}))
    assert stamp(src) == [f"{sha(SERIES['0001-one.patch'])}  0001-one.patch"]  # 0002 and 0003 reversed, nothing half
    assert (src / "a.txt").read_text() == "".join(A1) and not (src / "new.h").exists()


def test_a_tree_from_the_old_build_sh_gets_its_copies_and_a_hand_patched_one_stops(tmp_path, capsys):
    src, patches = tree(tmp_path / "src"), write_series(tmp_path / "p", SERIES)
    pt.apply(src, patches)
    shutil.rmtree(src / ".lds-patches.d")  # build.sh before patchtool recorded hashes only
    age(src)
    pt.apply(src, patches)
    assert capsys.readouterr().out.count("already applied") == 3 and len(list((src / ".lds-patches.d").iterdir())) == 3
    assert all(f.stat().st_mtime == OLD for f in src.iterdir() if f.is_file() and f.name != ".lds-patches")

    (src / ".lds-patches.d/0002-two.patch").unlink()
    (src / ".lds-patches").write_text(stamp(src)[0] + "\n" + "0" * 64 + "  0002-two.patch\n")  # a version not kept
    with pytest.raises(pt.Stop, match=r"another version of 0002-two\.patch is applied"):
        pt.apply(src, patches)


def test_check_and_regen_against_pristine_sources(tmp_path):
    if "GNU patch" not in subprocess.run(["patch", "--version"], capture_output=True, text=True).stdout:
        pytest.skip("this patch (macOS: Apple's 2.0) applies an offset without reporting it; check() reads GNU's")
    pristine, patches = tree(tmp_path / "pristine"), write_series(tmp_path / "p", SERIES)
    assert pt.check(pristine, patches) == []
    moved = tmp_path / "moved"  # the same patches made against a file with two more lines on top: offsets
    shutil.copytree(pristine, moved)
    (moved / "c.txt").write_text("x\ny\n" + (moved / "c.txt").read_text(), newline="\n")
    problems = pt.check(moved, patches)
    assert len(problems) == 1 and problems[0].startswith("0003-three.patch: ") and "offset 2 lines" in problems[0]
    out = tmp_path / "out"
    pt.regen(moved, out, patches)  # a rebase: written again with exact line numbers
    assert pt.check(moved, out) == [] and (out / "0001-one.patch").read_text() == SERIES["0001-one.patch"]
    assert (out / "0003-three.patch").read_text().split("\n", 1)[0] == "LDS-Features: three"
    applied = tree(tmp_path / "applied")
    pt.apply(applied, patches)
    assert pt.check(pristine, patches, tree=applied) == []
    (applied / "b.txt").write_text("edited by hand\n")
    assert pt.check(pristine, patches, tree=applied) == [f"b.txt differs from {applied / 'b.txt'}"]
    hand = tree(tmp_path / "hand")
    pt.apply(hand, patches)
    (hand / ".lds-patches").write_text(stamp(hand)[0] + "\n")  # 0002 and 0003 applied by hand: the files match
    assert pt.check(pristine, patches, tree=hand) == [
        f"{hand / '.lds-patches'} does not record the series from 0002-two.patch on: apply starts there"
    ]
    assert pt.hunk_errors(SERIES["0001-one.patch"].replace("@@ -1,6 +1,6 @@", "@@ -1,7 +1,6 @@")) == [
        "@@ -1,7 +1,6 @@: 6 old and 6 new lines"
    ]


def test_check_reads_only_hunk_reports_and_hashes_the_file_bytes(tmp_path):
    """A clean patch to a file named like a problem is clean; the sha is that of the bytes sha256sum hashes."""
    pristine = tmp_path / "pristine"
    pristine.mkdir()
    (pristine / "scroll_offset_FAILED.h").write_text("".join(LINES["a.txt"]))
    text = diff("one", {"scroll_offset_FAILED.h": (LINES["a.txt"], A1)})
    patches = write_series(tmp_path / "p", {"0001-one.patch": text})
    assert pt.check(pristine, patches) == []
    (patches / "0001-one.patch").write_bytes(text.replace("\n", "\r\n", 1).encode())
    (p,) = pt.series(patches)
    assert "\r" in p.text and p.sha == hashlib.sha256((patches / "0001-one.patch").read_bytes()).hexdigest()


def test_check_accepts_stripped_empty_context_lines_in_older_patches(tmp_path):
    pristine = tmp_path / "src"
    pristine.mkdir()
    before, after = ["a\n", "\n", "b\n"], ["a\n", "\n", "c\n"]
    (pristine / "x").write_text("".join(before))
    text = diff("one", {"x": (before, after)}).replace("\n \n", "\n\n")
    patches = write_series(tmp_path / "series", {"0001-one.patch": text})
    assert pt.check(pristine, patches) == []


# ---- build.sh end to end, with stand-ins for the toolchain and ninja ------------------------------------------------

NINJA = """#!/bin/sh
if [ "$4" = lds-cache-probe ]; then
  if head -n 1 "$2/.ninja_log" 2>/dev/null | grep -q v999; then
    rm "$2/.ninja_log"
    echo 'ninja: warning: build log version is too new; starting over' >&2
  fi
  exit 0
fi
if [ "$3" = -n ]; then
  echo 'ninja: no work to do.'
  exit 0
fi
[ "$3" != build.ninja.stamp ] || exit 0
# ninja -C out/lds -j N chrome: an install's worth of outputs
mkdir -p "$2/locales" && printf 'ELF %s' "$(cat a.txt b.txt | sha256sum)" > "$2/chrome" && : > "$2/locales/en-US.pak"
echo built >> "$NINJA_LOG"
"""


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A repository copy with the fixture series, a source tree already extracted, and stand-ins on PATH."""
    if sys.platform != "linux":
        pytest.skip("build.sh, Linux's recipe (GNU realpath; Windows: win/build.cmd, macOS: mac/build.sh)")
    here = tmp_path / "repo/native/chromium"
    here.mkdir(parents=True)
    for f in ("build.sh", "patchtool.py"):
        shutil.copy(REPO / "native/chromium" / f, here / f)
    shutil.copy(REPO / "native/ninja.sh", here.parent / "ninja.sh")
    shutil.copy(REPO / "native/preflight.py", here.parent / "preflight.py")
    (here / "args.gn").write_text("is_debug = false\nproprietary_codecs = true\nenable_widevine = true\n")
    (here / "VERSION").write_text("CHROMIUM_VERSION=1.2.3.4\nTARBALL=chromium-1.2.3.4-lite.tar.xz\n")
    write_series(here / "patches", SERIES)
    src = tree(tmp_path / "work/chromium-1.2.3.4")
    for f in ("third_party/llvm-build/Release+Asserts/bin/clang", "third_party/node/linux/node-linux-x64/bin/node",
              "third_party/dawn/tools/golang/linux-amd64/bin/go", "third_party/cpython3/host/bin/python3",
              "out/gn-bin/gn"):  # fmt: skip
        (src / f).parent.mkdir(parents=True, exist_ok=True)
        (src / f).write_text("#!/bin/sh\n")
        (src / f).chmod(0o755)
    (src / "out/gn-bin/gn").write_text('#!/bin/sh\ntouch "$2/build.ninja"\n')
    for d in ("third_party/rust-toolchain", "build/linux/debian_bullseye_amd64-sysroot"):
        (src / d).mkdir(parents=True)
    for name, pin in PINS.items():  # patch 0061's zxing-cpp and 0196's kvazaar, already unpacked at the pinned archives
        (src / f"third_party/lds_{name}/src").mkdir(parents=True)
        (src / f"third_party/lds_{name}/src/.lds-sha256").write_text(pin + "\n")
    (src / "third_party/hyphenation-patterns/hyb").mkdir(parents=True)  # patch 0144's, copied next to the browser
    for f in ("hyb/hyph-en-us.hyb", "LICENSE"):
        (src / "third_party/hyphenation-patterns" / f).write_text("x")
    # the Blink runtime features build.sh reads with the tree's json5 parser (here a stand-in on the stdlib)
    (src / "third_party/pyjson5/src/json5").mkdir(parents=True)
    (src / "third_party/pyjson5/src/json5/__init__.py").write_text("import json\nloads = json.loads\n")
    features = src / "third_party/blink/renderer/platform/runtime_enabled_features.json5"
    features.parent.mkdir(parents=True)
    features.write_text(json.dumps({"data": [{"name": "Phone", "status": {"Android": "stable"}}]}))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ninja").write_text(NINJA)
    (bin_dir / "curl").write_text("#!/bin/sh\necho 'no download expected' >&2\nexit 1\n")  # the tree is there
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("NINJA_LOG", str(tmp_path / "ninja.log"))
    monkeypatch.setenv("LDS_BUILD_LOCK", str(tmp_path / "build.lock"))
    monkeypatch.delenv("LDS_VERSION_FILE", raising=False)
    monkeypatch.delenv("LDS_CCACHE", raising=False)
    monkeypatch.delenv("LDS_NINJA", raising=False)
    monkeypatch.delenv("LDS_CHROMIUM_STAGE", raising=False)
    monkeypatch.setenv("LDS_PREFLIGHT", "warn")  # a fixture tree: whatever disk and memory the test host has
    return here, src, bin_dir


PINS = {
    name: (REPO / "native/chromium/build.sh").read_text().split(f"{name.upper()}_SHA256=")[1].split()[0]
    for name in ("zxing", "kvazaar")
}


def build(here: Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """build.sh of the fake tree for its pinned release (LDS_BUILD_PINNED: no Stable check over the network)."""
    work, dest = here.parents[2] / "work", here.parents[2] / "opt/lds-chromium-1.2.3.4"
    return subprocess.run(["bash", str(here / "build.sh"), str(work), str(dest)], capture_output=True, text=True,
                          env={**os.environ, "LDS_BUILD_PINNED": "1", **(env or {})})  # fmt: skip


def test_cached_tarball_is_verified_before_extraction(checkout):
    here, src, _ = checkout
    archive = Path(shutil.make_archive(str(src) + "-lite", "xztar", src.parent, src.name))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with (here / "VERSION").open("a") as version:
        version.write(f"TARBALL_SHA256={digest}\n")
    src.rename(src.with_name("original"))
    data = archive.read_bytes()
    archive.write_bytes(data + b"unexpected")
    bad = build(here)
    assert bad.returncode != 0 and "FAILED" in bad.stdout and not src.exists()
    archive.write_bytes(data)
    result = build(here)
    assert result.returncode == 0, result.stderr
    assert (src / "new.h").read_text() == "// made by 0003\n"


def test_build_sh_rebuilds_a_changed_patch_without_extracting_the_tree_again(checkout):
    here, src, _ = checkout
    r = build(here)
    assert r.returncode == 0, r.stderr
    assert "applied: 0003-three.patch" in r.stdout and (src / "new.h").exists()
    inode, manifest = src.stat().st_ino, here.parents[2] / "opt/lds-chromium-1.2.3.4/lds-build.json"
    first = json.loads(manifest.read_text())
    assert first["features"] == ["one", "two", "three", "proprietary_codecs", "widevine"]
    assert first["blink_features"] == {"Android": ["Phone"], "ChromeOS": [], "Linux": [], "Mac": [], "Win": []}
    (here / "patches/0002-two.patch").write_text(TWO_B)
    r = build(here)
    assert r.returncode == 0, r.stderr
    assert "reversed: 0002-two.patch" in r.stdout and "applied: 0002-two.patch" in r.stdout
    assert src.stat().st_ino == inode and "no download expected" not in r.stderr  # the same tree, nothing fetched
    assert "b by 0002 v2" in (src / "b.txt").read_text()
    second = json.loads(manifest.read_text())
    assert {p["name"]: p["sha256"] for p in second["patches"]}["0002-two.patch"] == sha(TWO_B)
    assert second["chrome_sha256"] != first["chrome_sha256"]  # the stand-in ninja built the changed source
    assert (here.parents[2] / "ninja.log").read_text() == "built\nbuilt\n"


@pytest.mark.parametrize("name", PINS)
def test_a_library_comes_from_its_pinned_archive_or_not_at_all(checkout, name):
    """zxing-cpp and kvazaar: a tree without the pinned release downloads its archive and stops before any patch or
    ninja when its SHA-256 is not the pinned one, keeping what it had."""
    here, src, bin_dir = checkout
    stamp = src / f"third_party/lds_{name}/src/.lds-sha256"
    stamp.write_text("an older pin\n")
    (bin_dir / "curl").write_text('#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\necho tampered > "$2"\n')
    r = build(here)
    assert r.returncode != 0 and "FAILED" in r.stdout + r.stderr
    assert stamp.read_text() == "an older pin\n" and not (src / ".lds-patches").exists()
    assert not (here.parents[2] / "ninja.log").exists()


def test_incompatible_ninja_cannot_destroy_the_real_cache(checkout):
    here, src, _ = checkout
    out = src / "out/lds"
    out.mkdir()
    log = out / ".ninja_log"
    log.write_text("# ninja log v999\nexisting build records\n")

    result = build(here, env={"LDS_CHROMIUM_STAGE": "plan"})

    assert result.returncode != 0
    assert "build log version is too new" in result.stderr
    assert "LDS_NINJA" in result.stderr
    assert log.read_text() == "# ninja log v999\nexisting build records\n"
    assert not (src / ".lds-patches").exists()


def test_plan_and_build_preserve_args_and_skip_install(checkout):
    here, src, _ = checkout
    result = build(here, env={"LDS_CHROMIUM_STAGE": "plan"})
    assert result.returncode == 0, result.stderr
    assert "no work to do" in result.stdout
    assert not (here.parents[2] / "ninja.log").exists()
    out = src / "out/lds"
    os.utime(out / "args.gn", (OLD, OLD))
    os.utime(out / "build.ninja", (OLD, OLD))

    result = build(here, env={"LDS_CHROMIUM_STAGE": "build"})

    assert result.returncode == 0, result.stderr
    assert (out / "args.gn").stat().st_mtime == OLD
    assert (out / "build.ninja").stat().st_mtime == OLD
    assert (out / "chrome").exists()
    assert not (here.parents[2] / "opt").exists()
    assert "cc_wrapper" not in (src / "out/lds/args.gn").read_text()


def test_build_sh_compiles_through_ccache_when_asked(checkout):
    here, src, bin_dir = checkout
    if shutil.which("ccache", path="/usr/bin:/bin") is None:
        r = build(here, env={"LDS_CCACHE": "1"})
        assert r.returncode == 1 and "LDS_CCACHE=1 but ccache is not installed" in r.stderr
    (bin_dir / "ccache").write_text('#!/bin/sh\nexec "$@"\n')
    (bin_dir / "ccache").chmod(0o755)
    assert build(here, env={"LDS_CCACHE": "0"}).returncode == 0  # 0 is off
    assert "cc_wrapper" not in (src / "out/lds/args.gn").read_text()
    r = build(here, env={"LDS_CCACHE": "1"})
    assert r.returncode == 0, r.stderr
    assert (src / "out/lds/args.gn").read_text().splitlines()[-1] == 'cc_wrapper = "ccache"'
