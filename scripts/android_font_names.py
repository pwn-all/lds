"""Writes backend/lds/runtime/browser/android_fonts/names.json: per Android release, the English full name and
PostScript name of each face of every file its fonts.xml names, as the release installs the file: AOSP at its first
tag, the prebuilt_font module's src under that release's build flags (a module may install another file or version
than the one of its name: NotoSansCJK-Regular.ttc is NotoSansCJK-wght-400-900.otf.ttc, Android 17's Hebrew is 3.001).
These are the names Chrome on Android's local() finds (content/browser/font_unique_name_lookup: every face's English
full and PostScript name, nothing else), which LDS's Android fontconfig gives the host's files (android_fonts).
Rerun when a release is added (downloads go to ~/.cache/lds-aosp, by git blob):
    python3 -I scripts/android_font_names.py
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import posixpath
import re
import struct
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "backend/lds/runtime/browser/android_fonts"
OUT = DIR / "names.json"
CACHE = Path.home() / ".cache/lds-aosp"
SHA256: set[str] = set()  # of every font file read: a library's copy of one is LDS's, never a device's own
AOSP = "https://android.googlesource.com"
# the release's first tag and its release configuration (the newest one that tag has; none before Android 15)
RELEASES = {13: ("android-13.0.0_r1", None), 14: ("android-14.0.0_r1", None), 15: ("android-15.0.0_r1", "ap3a"),
            16: ("android-16.0.0_r1", "bp2a"), 17: ("android-17.0.0_r1", "cp2a")}  # fmt: skip
REPOS = ("platform/external/noto-fonts", "platform/external/roboto-fonts", "platform/external/roboto-flex-fonts",
         "platform/external/google-fonts/carrois-gothic-sc", "platform/external/google-fonts/coming-soon",
         "platform/external/google-fonts/cutive-mono", "platform/external/google-fonts/dancing-script",
         "platform/external/google-fonts/source-sans-pro", "platform/frameworks/base")  # fmt: skip
# soong config variables build/make sets from a release flag
SOONG = {"use_var_font": "RELEASE_PACKAGE_VARIABLE_NOTO_SANS_CJK"}


def get(url: str) -> bytes:
    """The URL's body; gitiles answers 429 after some tens of requests: wait as it says, then again."""
    req = urllib.request.Request(url, headers={"User-Agent": "lds-build"})  # noqa: S310 - AOSP's https host
    for attempt in range(12):
        try:
            with urllib.request.urlopen(req, timeout=600) as r:  # noqa: S310
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or attempt == 11:
                raise
            time.sleep(float(e.headers.get("Retry-After") or 15 * (attempt + 1)))
    raise AssertionError("unreachable")


def blob(repo: str, tag: str, path: str, oid: str) -> bytes:
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / oid
    if not f.exists():
        f.write_bytes(base64.b64decode(get(f"{AOSP}/{repo}/+/refs/tags/{tag}/{path}?format=TEXT")))
    return f.read_bytes()


def tree(repo: str, tag: str, sub: str = "") -> dict[str, str]:
    """path -> blob id of every file under `sub` at `tag` (none: a repository that tag has not)."""
    try:
        text = get(f"{AOSP}/{repo}/+/refs/tags/{tag}/{sub}?format=JSON&recursive=1")[4:]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}
        raise
    return {(f"{sub}/" if sub else "") + e["name"]: e["id"] for e in json.loads(text)["entries"] if e["type"] == "blob"}


def flags(tag: str, config: str | None) -> Callable[[str], str]:
    """A release flag's value in the release configuration (its own over those it inherits, a later parent over an
    earlier; else the flag's declared default), read when asked."""
    repo = "platform/build/release"
    files = tree(repo, tag) if config else {}

    def read(path: str) -> str:
        return blob(repo, tag, path, files[path]).decode() if path in files else ""

    def value(text: str) -> str:
        m = re.search(r'string_value:\s*"([^"]*)"|bool_value:\s*(\w+)', text)
        return (m[1] if m[1] is not None else m[2]) if m else ""

    def chain(name: str) -> list[str]:  # the configurations, the weakest first
        parents = re.findall(r'inherits:\s*"([^"]+)"', read(f"release_configs/{name}.textproto"))
        return [*(c for parent in parents for c in chain(parent)), name]

    order = chain(config) if config else []

    @functools.cache
    def flag(name: str) -> str:
        got = [value(read(f"flag_values/{c}/{name}.textproto")) for c in order]
        return next((v for v in reversed(got) if v), value(read(f"flag_declarations/{name}.textproto")))

    return flag


def blocks(bp: str) -> list[str]:
    """The top-level module blocks of an Android.bp (comments dropped)."""
    bp = re.sub(r"//[^\n]*", "", bp)
    out, depth, start = [], 0, 0
    for i, c in enumerate(bp):
        if c == "{":
            depth, start = depth + 1, start if depth else i
        elif c == "}":
            depth -= 1
            if depth == 0:
                out.append(bp[start : i + 1])
    return out


def module_src(block: str, name: str, values: Callable[[str], str]) -> list[str]:
    """The module's src under the flags, best first: a plain path, a select() on a release flag, a soong config
    variable's, or a prebuilt_versioned_font's <versionDir>/<the flag's version, else its default>/<fontFile>."""
    for var, flag in SOONG.items():
        m = re.search(rf'{var}:\s*\{{\s*src:\s*"([^"]+)"', block)
        if m and values(flag) == "true":
            return [m[1]]
    m = re.search(r'src:\s*select\(release_flag\("(\w+)"\),\s*\{(.*?)\}\s*\)', block, re.S)
    if m:
        cases = dict(re.findall(r'"?([\w.]+)"?:\s*"([^"]+)"', m[2]))
        return [x for x in (cases.get(values(m[1])), cases.get("default")) if x]
    if m := re.search(r'versionFlag:\s*"(\w+)"', block):
        attr = {k: v for k, v in re.findall(r'(\w+):\s*"([^"]*)"', block)}
        folder, file = attr.get("versionDir", "font"), attr.get("fontFile", name)
        return [posixpath.normpath(f"{folder}/{v}/{file}") for v in (values(m[1]), attr.get("defaultVersion")) if v]
    m = re.search(r'\bsrc:\s*"([^"]+)"', block)
    return [m[1]] if m else []


def faces(data: bytes) -> list[int]:
    if data[:4] == b"ttcf":
        n = struct.unpack(">I", data[8:12])[0]
        return list(struct.unpack(f">{n}I", data[12 : 12 + 4 * n]))
    return [0]


def english_names(data: bytes, off: int) -> list[str]:
    """[full name, PostScript name] of the face at `off`: the en-US record, else Mac English, else the first (skrifa's
    english_or_first; its rank for an unmapped language is not modelled: every AOSP font has en-US names)."""
    tables = struct.unpack(">H", data[off + 4 : off + 6])[0]
    toff = next(o for i in range(tables)
                for tag, _sum, o, _len in [struct.unpack(">4sIII", data[off + 12 + 16 * i : off + 28 + 16 * i])]
                if tag == b"name")  # fmt: skip
    count, strings = struct.unpack(">HH", data[toff + 2 : toff + 6])
    out = []
    for nid in (4, 6):
        found: dict[str, str] = {}
        for i in range(count):
            p, _e, lang, n, ln, o = struct.unpack(">HHHHHH", data[toff + 6 + 12 * i : toff + 18 + 12 * i])
            if n != nid:
                continue
            raw = data[toff + strings + o : toff + strings + o + ln]
            s = raw.decode("mac_roman") if p == 1 else raw.decode("utf-16-be")
            rank = "en-US" if lang == 0x409 and p == 3 else "en" if lang == 0 and p == 1 else "first"
            found.setdefault(rank, s)
        out.append(found.get("en-US") or found.get("en") or found.get("first") or "")
    return out


def release_names(release: int) -> dict[str, list[list[str]]]:
    tag, config = RELEASES[release]
    xml = DIR / f"android-{min(release, 16)}.xml"
    wanted = {(f.text or "").strip() for f in ET.parse(xml).getroot().iter("font")} - {""}  # noqa: S314 - ours
    values = flags(tag, config)
    out: dict[str, list[list[str]]] = {}
    for repo in REPOS:
        files = tree(repo, tag, "data/fonts" if repo.endswith("frameworks/base") else "")
        for bp in sorted(p for p in files if p.endswith("Android.bp")):
            folder = bp.rsplit("/", 1)[0] + "/" if "/" in bp else ""
            for block in blocks(blob(repo, tag, bp, files[bp]).decode()):
                name = re.search(r'\bname:\s*"([^"]+)"', block)
                if not name or name[1] not in wanted or name[1] in out:
                    continue
                src = next((x for x in module_src(block, name[1], values) if folder + x in files), None)
                if src is None:
                    continue
                data = blob(repo, tag, folder + src, files[folder + src])
                SHA256.add(hashlib.sha256(data).hexdigest())
                out[name[1]] = [english_names(data, off) for off in faces(data)]
                print(release, name[1], "<-", repo.rsplit("/", 1)[-1], folder + src, out[name[1]][:1], flush=True)
    print(release, "not in AOSP:", sorted(wanted - set(out)), flush=True)
    return out


def main() -> None:
    names: dict[str, dict[str, list[list[str]]]] = {}
    for release in RELEASES:
        for file, faces_ in release_names(release).items():
            by = names.setdefault(file, {})
            if not by or by[max(by, key=int)] != faces_:  # a release's entry holds until a later one differs
                by[str(release)] = faces_
    comment = (
        "Written by scripts/android_font_names.py: file -> {first release: [[full name, PostScript name] per "
        "face]}, the names of the file as that release and the later ones without an entry install it"
    )
    releases = {str(r): {"tag": t, "config": c} for r, (t, c) in RELEASES.items()}
    files = ",\n".join(f"    {json.dumps(f)}: {json.dumps(by, ensure_ascii=False)}" for f, by in sorted(names.items()))
    OUT.write_text(f'{{\n  "comment": {json.dumps(comment)},\n  "releases": {json.dumps(releases)},\n'
                   f'  "aosp_sha256": {json.dumps(sorted(SHA256))},\n'
                   f'  "names": {{\n{files}\n  }}\n}}\n', encoding="utf-8")  # fmt: skip
    print("wrote", OUT, len(names), "files")


if __name__ == "__main__":
    main()
