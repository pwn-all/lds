#!/usr/bin/env python3
"""The part of patches that changes one subtree, as a patch of that subtree (the LDS Chromium series'
SwiftShader and Dawn changes for the WebKit prefix's own SwiftShader and Dawn, build.sh).

  subtree.py DIR PATCH...   each PATCH's files under DIR/ (e.g. third_party/swiftshader), DIR/ removed from their
                            paths, in the order given, to stdout; the other files and the headers are left out
"""

import re
import sys
from pathlib import Path


def sections(text: str) -> list[tuple[str, str]]:
    """(path, section) for each file of a unified diff: from its --- line to the next file's."""
    out: list[tuple[str, str]] = []
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        if lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            path = re.sub(r"^b/", "", lines[i + 1][4:].split("\t")[0].strip())
            j = i + 2
            while j < len(lines) and not (lines[j].startswith("--- ") and j + 1 < len(lines)
                                          and lines[j + 1].startswith("+++ ")):  # fmt: skip
                j += 1
            out.append((path, "".join(lines[i:j])))
            i = j
        else:
            i += 1
    return out


def subtree(directory: str, text: str) -> str:
    prefix = directory.rstrip("/") + "/"
    kept = []
    for path, section in sections(text):
        if path.startswith(prefix):
            kept.append(section.replace(f"a/{prefix}", "a/", 1).replace(f"b/{prefix}", "b/", 1))
    return "".join(kept)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sys.stdout.write("".join(subtree(sys.argv[1], Path(p).read_text()) for p in sys.argv[2:]))
