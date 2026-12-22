#!/usr/bin/env python3
"""The prefix's hyphenation dictionaries (build.sh, patch 0122): Debian's and tex-hyphen's patterns in the form
libhyphen needs.

  hyphenation.py DEBIAN_DIR TEX_DIR OUT_DIR   DEBIAN_DIR/hyph_xx_YY.dic and TEX_DIR/hyph-xx.pat.txt -> OUT_DIR

libhyphen applies one pattern at each letter, that of the longest pattern beginning which ends there, so a dictionary
has to hold every shorter pattern merged into the longer ones. Debian ships several (Czech, Slovak, Norwegian, Russian,
Ukrainian) without that step: most of their break points never appear. WebKit reads UTF-8, so all are converted to it.
"""

import re
import sys
from pathlib import Path

DEBIAN = ("en_US", "en_GB", "de_DE", "fr_FR", "es_ES", "it_IT", "pt_PT", "nl_NL", "sv_SE", "nb_NO", "da_DK", "pl_PL",
          "cs_CZ", "hu_HU", "ru_RU", "hr_HR", "sk_SK", "ca_ES")  # fmt: skip
# languages whose break points in Safari are those of the TeX patterns
TEX = {"fi_FI": "fi", "uk_UA": "uk", "el_GR": "el-monoton"}
SETTING = re.compile(
    r"(LEFTHYPHENMIN|RIGHTHYPHENMIN|COMPOUNDLEFTHYPHENMIN|COMPOUNDRIGHTHYPHENMIN|NOHYPHEN|NEXTLEVEL)\b"
)


def merged(patterns: list[str]) -> list[str]:
    """Each beginning of a pattern with the values of all patterns that end where it ends."""
    values: dict[str, list[int]] = {}
    for p in patterns:
        letters, v = "", [0]
        for c in p:
            if c.isascii() and c.isdigit():
                v[-1] = int(c)
            else:
                letters += c
                v.append(0)
        values[letters] = [max(a, b) for a, b in zip(v, values.get(letters, v), strict=True)]
    out = []
    for state in sorted({letters[:n] for letters in values for n in range(1, len(letters) + 1)}):
        v = [0] * (len(state) + 1)
        for at in range(len(state)):
            for i, x in enumerate(values.get(state[at:], ()), at):
                v[i] = max(v[i], x)
        if any(v):
            out.append("".join(str(n or "") + c for n, c in zip(v, state + "\0", strict=True)).rstrip("\0"))
    return out


def prepared(text: str) -> str:
    """The lines of a dictionary (without the character set) with the patterns of each level merged."""
    out: list[str] = []
    level: list[str] = []
    for line in [*text.splitlines(), "NEXTLEVEL"]:
        line = line.strip()
        if not line or line[0] in "%#":
            continue
        if not SETTING.match(line):
            level.append(line.split()[0])
            continue
        # a pattern with "/" changes the spelling at its break and stays as it is
        out += [p for p in level if "/" in p] + merged([p for p in level if "/" not in p])
        level = []
        out.append(line)
    return "\n".join(out[:-1]) + "\n"


def main(debian: Path, tex: Path, out: Path) -> None:
    for name in DEBIAN:
        charset, body = (debian / f"hyph_{name}.dic").read_bytes().split(b"\n", 1)
        text = body.decode(charset.decode("ascii").strip().lower().replace("iso8859-", "iso-8859-"))
        (out / f"hyph_{name}.dic").write_text("UTF-8\n" + prepared(text), "utf-8")
    for name, lang in TEX.items():
        text = (tex / f"hyph-{lang}.pat.txt").read_text("utf-8")
        (out / f"hyph_{name}.dic").write_text("UTF-8\nLEFTHYPHENMIN 2\nRIGHTHYPHENMIN 2\n" + prepared(text), "utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*map(Path, sys.argv[1:]))
