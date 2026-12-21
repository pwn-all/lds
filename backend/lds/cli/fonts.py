"""`lds fonts sets`, `lds fonts fetch [SET ...]`: the open fonts LDS downloads into the font library
(lds.devicelab.open_fonts; POST /device-lab/fonts/open); `lds fonts import-system [--snapshot ID]`: this licensed
machine's own font files into it (POST /device-lab/fonts/system), only the device's by SHA-256 with a snapshot;
`lds fonts import PATH...`: the user's own font files, directories and zip/tar archives (copied from their Mac or
Windows PC; their licence), each file's platform given or detected (POST /device-lab/fonts/import)."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

from lds.core.config import Settings

DONE = {"succeeded", "failed", "cancelled", "interrupted"}


def add_parsers(sub: Any) -> None:
    f = sub.add_parser("fonts", help="open fonts for the font library (Android's fonts.xml, Noto CJK and emoji, ...)")
    fsub = f.add_subparsers(dest="action", required=True)
    fsub.add_parser("sets", help="the sets, their size and how much of each the library holds")
    fetch = fsub.add_parser("fetch", help="download sets from their official sources (SHA-256 checked) and wait")
    fetch.add_argument("sets", nargs="*", help="android, cjk, emoji, desktop, scripts, emoji-3d (default: all but the "
                       "last, 218 MiB)")  # fmt: skip
    fetch.add_argument("--no-wait", action="store_true", help="print the job id and return")
    imp = fsub.add_parser("import-system", help="copy this machine's own font files into the library (a licensed "
                          "Mac or Windows PC: the fonts of a device of its OS for every host)")  # fmt: skip
    imp.add_argument("--snapshot", help="only the files of this snapshot's device (its fonts.faces: by SHA-256, else "
                     "by PostScript name)")  # fmt: skip
    imp.add_argument("--dry-run", action="store_true", help="list what would be copied")
    imp.add_argument("--no-wait", action="store_true", help="print the job id and return")
    up = fsub.add_parser("import", help="copy your own font files (files, directories, zip/tar archives, e.g. from "
                         "your Mac or Windows PC) into the library; you are responsible for their licence")  # fmt: skip
    up.add_argument("paths", nargs="+", help="font files (.ttf .otf .ttc), directories of them, zip or tar archives")
    up.add_argument(
        "--platform",
        choices=["mac", "macos", "windows", "android", "linux"],
        help="the OS the files come from (default: detected per file; unknown ones serve every OS)",
    )
    up.add_argument("--dry-run", action="store_true", help="list what would be added and each file's platform")
    up.add_argument("--no-wait", action="store_true", help="print the job id and return")
    f.set_defaults(fn=cmd_fonts)


def collect(paths: list[str]) -> tuple[list[Path], list[Path]]:
    """(font files, archives) under `paths`: files as given, directories walked (no symbolic link followed into
    another directory; a link to a file is its target)."""
    from lds.devicelab.fonts import ARCHIVE_EXTS, FONT_EXTS

    fonts: list[Path] = []
    archives: list[Path] = []
    for arg in paths:
        root = Path(arg).expanduser()
        if not root.exists():
            sys.exit(f"{arg}: no such file or directory")
        found = [root] if root.is_file() else sorted(Path(d) / n for d, _s, ns in os.walk(root) for n in ns)
        for p in found:
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.suffix.lower() in FONT_EXTS:
                fonts.append(p)
            elif p.name.lower().endswith(ARCHIVE_EXTS):
                archives.append(p)
    return fonts, archives


def pack(fonts: list[Path], tar_path: Path) -> None:
    """The loose font files in one uncompressed tar, each under its absolute path without the root or drive: the
    server reads a Mac's /System/Library/Fonts or a PC's Windows/Fonts from it (fonts.path_platform)."""
    with tarfile.open(tar_path, "w", dereference=True) as tar:
        for p in fonts:
            full = p.absolute()
            tar.add(full, arcname=full.relative_to(full.anchor).as_posix(), recursive=False)


def cmd_fonts(args: argparse.Namespace, settings: Settings) -> int:
    from lds.cli.main import Client, _print, _table

    c = Client(settings)
    if args.action == "sets":
        doc = c.call("GET", "/device-lab/fonts/open")
        _table([{"set": k, **v, "MiB": v["bytes"] >> 20} for k, v in doc["sets"].items()],
               ["set", "files", "installed", "MiB", "description"])  # fmt: skip
        return 0
    if args.action == "import-system":
        body = {"snapshot_id": args.snapshot, "dry_run": args.dry_run}
        job_id = c.call("POST", "/device-lab/fonts/system", json=body)["job_id"]
    elif args.action == "import":
        fonts, archives = collect(args.paths)
        if not fonts and not archives:
            sys.exit("no font file (.ttf .otf .ttc) or zip/tar archive under the given paths")
        with tempfile.TemporaryDirectory(prefix="lds-fonts-") as tmp, contextlib.ExitStack() as stack:
            uploads = list(archives)
            if fonts:
                pack(fonts, Path(tmp) / "fonts.tar")
                uploads.append(Path(tmp) / "fonts.tar")
            files = [("files", (p.name, stack.enter_context(p.open("rb")))) for p in uploads]
            form = {"platform": args.platform or "", "dry_run": str(args.dry_run).lower()}
            print(f"uploading {len(fonts)} font files and {len(archives)} archives", file=sys.stderr)
            job_id = c.call("POST", "/device-lab/fonts/import", files=files, data=form)["job_id"]
    else:
        job_id = c.call("POST", "/device-lab/fonts/open", json={"sets": args.sets} if args.sets else {})["job_id"]
    if args.no_wait:
        print(job_id)
        return 0
    while (job := c.call("GET", f"/jobs/{job_id}"))["status"] not in DONE:
        print(f"\r{round(job['progress'] * 100):3d}%  {job['message'] or job['status']}"[:120].ljust(80), end="",
              file=sys.stderr, flush=True)  # fmt: skip
        time.sleep(1)
    print(file=sys.stderr)
    result = job.get("result") or {}
    keys = {"import-system": ("files", "present", "matched", "missing", "refused", "dry_run"),
            "import": ("present", "skipped", "platforms", "refused", "dry_run"),
            "fetch": ("present", "licenses")}[args.action]  # fmt: skip
    _print({"status": job["status"], "added": len(result.get("added", [])), **{k: result.get(k) for k in keys},
            "error": job.get("error")})  # fmt: skip
    return 0 if job["status"] == "succeeded" else 1
