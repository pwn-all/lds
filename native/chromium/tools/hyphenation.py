"""Build the profile dictionaries for Chromium's Minikin reader (patch 0151).

Use the same Debian and Finnish sources as native/webkit/build.sh for macOS.
Android uses the AOSP Polish patterns, including their exception list.
"""

import base64
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

DEBIAN = "https://deb.debian.org/debian/pool/main"
TEX = (
    "https://raw.githubusercontent.com/hyphenation/tex-hyphen/5684c0f51c0b81133db2efbe60a408b4155a3ff5/"
    "hyph-utf8/tex/generic/hyph-utf8/patterns"
)
AOSP = "https://android.googlesource.com/platform"
POLISH = f"{AOSP}/external/hyphenation-patterns/+/9ee8012e3501eb35082ddb3d2bec11eed20903aa/TeX/pl"
MINIKIN = f"{AOSP}/frameworks/minikin/+/05a978c36b4c81b8618fcc2c0f40f050053c8022/tools/mk_hyb_file.py"
PACKAGES = {
    "ca_ES": "7f1934e517032d94202ace3861d6701eca0dcbbabc642bd83099ad0933da907a",
    "cs_CZ": "9a376df00020ca9cd590d6ac40b363d3411491bc8f496d6a6b78cabfc4ad18c1",
    "es_ES": "a90dfae4d9d22b884eaba51ad410ea6fa127c887f6a159a16c5a22df411194ec",
    "hr_HR": "7ebb0dacef2e2fbb4a98b544cb48f35c8edaea911f30d537c1c070503dbb1c53",
    "pl_PL": "ffb78f9c8074694402ba0158365b5ac8eece355a2262aef62fe4720d57366438",
    "sk_SK": "b870574f6246b105ca2f23c682908a462fc703309ebb5328388302b5b0569dcd",
}
ANDROID = {
    "chr": "5eea154205e754f053c122c846a1f17d6274042a893777e6367a0b32cb40a27a",
    "hyp": "0e3fd28ea45ec144f5f1438a7bbfb5b55c14dd0cccfefe4ddfbe95fee14d82cf",
    "lic": "85fc3ce7f8224844a3ecedc592ea9dbb5f70b263056b4ad9eede702fed33dd05",
    "pat": "4b9c3583f176efb76dccee7e630ac7516567abd96dcbc3ebaa2388e795774b48",
}


def fetch(cache: Path, url: str, digest: str) -> Path:
    path = cache / url.rsplit("/", 1)[1]
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
        return path
    gitiles = url.startswith(AOSP)
    data = subprocess.check_output(["curl", "-fsSL", "--retry", "3", url + ("?format=TEXT" if gitiles else "")])
    if gitiles:
        data = base64.b64decode(data, validate=True)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected SHA-256 for {url}")
    path.write_bytes(data)
    return path


def patterns(src: str, stem: Path) -> None:
    # Minikin accepts the TeX patterns for ordinary words. Compound separators
    # and Catalan spelling replacements at a middle dot have no .hyb encoding.
    words = src.split("NEXTLEVEL")[-1]
    pats = [
        s.split()[0]
        for line in words.splitlines()
        if (s := line.strip()) and not s.startswith(("%", "#")) and not s[0].isupper() and "/" not in s
    ]
    letters = sorted(set("".join(pats)) - set(".0123456789"))
    if not pats or not all((c.islower() or c in "-'’·") and len(c.upper()) == 1 for c in letters):
        raise ValueError(f"unexpected pattern alphabet for {stem}")
    stem.with_suffix(".chr.txt").write_text("".join(c + c.upper() + "\n" for c in letters), encoding="utf-8")
    stem.with_suffix(".pat.txt").write_text("\n".join(pats) + "\n", encoding="utf-8")
    stem.with_suffix(".hyp.txt").write_bytes(b"")


def build(cache: Path, out: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    mac, android = out / "mac", out / "android"
    mac.mkdir(parents=True)
    android.mkdir()
    tool = fetch(cache, MINIKIN, "10f37736aa9a4a69445fa12bf6d43bfc0e69fd284355a3cd973973e50bb04746")
    for locale, digest in PACKAGES.items():
        lang = locale[:2]
        package = f"libr/libreoffice-dictionaries/hyphen-{lang}_25.2.3-1_all.deb"
        if lang == "pl":
            package = "o/openoffice.org-hyphenation-pl/hyphen-pl_3.0a-4.4_all.deb"
        deb = fetch(cache, f"{DEBIAN}/{package}", digest)
        root = out.parent / f"deb-{lang}"
        subprocess.run(["dpkg-deb", "-x", deb, root], check=True)
        share = root / "usr/share"
        raw = (share / f"hyphen/hyph_{locale}.dic").read_bytes()
        encoding, body = raw.split(b"\n", 1)
        patterns(body.decode(encoding.strip().decode("ascii")), mac / f"hyph-{lang}")
        shutil.copyfile(share / f"doc/hyphen-{lang}/copyright", mac / f"COPYRIGHT-{lang}")
        (mac / f"hyph_{locale}.dic").write_bytes(raw)
    fi = fetch(cache, f"{TEX}/txt/hyph-fi.pat.txt", "ccabb0b3f403eca9999c0cd73b75d16b0220f2052d8f6aad2f98b5f1854dc027")
    patterns(fi.read_text("utf-8"), mac / "hyph-fi")
    notice = fetch(cache, f"{TEX}/tex/hyph-fi.tex", "cf68be5eb003d299f85f2b7185f31d8ff5799c19dfad3f0300eaf9843e9cc8d3")
    shutil.copyfile(notice, mac / notice.name)
    for suffix, digest in ANDROID.items():
        path = fetch(cache, f"{POLISH}/hyph-pl.{suffix}.txt", digest)
        shutil.copyfile(path, android / path.name)
    for directory in (mac, android):
        for pat in sorted(directory.glob("*.pat.txt")):
            # The AOSP compiler also reconstructs and verifies the three input files.
            subprocess.run([sys.executable, "-I", tool, pat, pat.with_suffix("").with_suffix(".hyb")], check=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
