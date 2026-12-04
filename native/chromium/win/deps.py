"""What build.sh adds to the source tree besides the series, for the Windows build (build.cmd runs it before GN):
zxing-cpp's barcode readers for BarcodeDetector.detect() (patch 0061, third_party/lds_zxing), the release archive
build.sh pins (its ZXING_VERSION and ZXING_SHA256, read from build.sh: one pin for both), unpacked into the tree
again when the pin changes; and the dependencies DEPS checks out for Linux only that the Windows build's font stack
takes from Linux's (win/patches: fontconfig), at the commits DEPS names. gclient sync brought the rest (clang, Rust,
node, Go, libclang, the hermetic Python).

    python deps.py SRC
"""

import hashlib
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def pin(name: str) -> str:
    text = (HERE.parent / "build.sh").read_text(encoding="utf-8")
    return re.search(rf"^{name}=([\w.]+)$", text, re.M).group(1)


# DEPS entries the Windows build needs although DEPS checks them out only for Linux
LINUX_DEPS = ("src/third_party/fontconfig/src",)


def linux_deps(src: Path) -> None:
    """Each of LINUX_DEPS at the commit DEPS names, fetched alone (no history) when it is not there yet."""
    import subprocess

    deps = (src / "DEPS").read_text(encoding="utf-8")
    base = re.search(r"'chromium_git': '([^']+)'", deps).group(1)
    for name in LINUX_DEPS:
        entry = rf"'{re.escape(name)}': {{\s*'url': Var\('chromium_git'\) \+ '([^']+)'"
        m = re.search(entry + r" \+ '@' \+ '([0-9a-f]{40})'", deps)
        if not m:
            sys.exit(f"DEPS names no commit of {name}")
        where, commit = src.parent / name, m.group(2)
        head = subprocess.run(["git", "-C", str(where), "rev-parse", "HEAD"], capture_output=True, text=True)
        if head.returncode == 0 and head.stdout.strip() == commit:
            continue
        where.mkdir(parents=True, exist_ok=True)
        for cmd in (["init", "-q"], ["fetch", "-q", "--depth", "1", base + m.group(1), commit],
                    ["checkout", "-q", "--detach", "FETCH_HEAD"]):  # fmt: skip
            subprocess.run(["git", "-C", str(where), *cmd], check=True)
        print(f"{name} at {commit}")


def zxing(src: Path) -> None:
    version, want = pin("ZXING_VERSION"), pin("ZXING_SHA256")
    dest = src / "third_party" / "lds_zxing" / "src"
    stamp = dest / ".lds-sha256"
    if stamp.is_file() and stamp.read_text().strip() == want:
        return
    url = f"https://github.com/zxing-cpp/zxing-cpp/releases/download/v{version}/zxing-cpp-{version}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "zxing-cpp.tar.gz"
        with urllib.request.urlopen(url, timeout=120) as r, archive.open("wb") as f:
            shutil.copyfileobj(r, f)
        got = hashlib.sha256(archive.read_bytes()).hexdigest()
        if got != want:
            sys.exit(f"zxing-cpp {version}: SHA-256 {got}, build.sh pins {want}")
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        with tarfile.open(archive) as t:
            for m in t.getmembers():  # --strip-components=1, as build.sh
                parts = Path(m.name).parts[1:]
                if not parts:
                    continue
                m.name = str(Path(*parts))
                t.extract(m, dest, filter="data")  # no links out of the tree, no absolute paths
    stamp.write_text(want + "\n")
    print(f"zxing-cpp {version} in {dest}")


if __name__ == "__main__":
    zxing(Path(sys.argv[1]))
    linux_deps(Path(sys.argv[1]))
