"""Writes backend/lds/devicelab/open_fonts.json: the open fonts `lds fonts fetch` downloads into the font library
(lds.devicelab.open_fonts), each pinned to its official source and its SHA-256, with the licence beside it:
- android: every file Android 13-16's fonts.xml names, from AOSP at TAG (platform/external/noto-fonts, roboto-fonts,
  roboto-flex-fonts, google-fonts/*, frameworks/base/data/fonts), as the device has them, and Noto Color Emoji
  (googlefonts/noto-emoji, which AOSP's source does not carry);
- emoji-3d: Noto 3D Emoji (218 MiB), which Google Play services gives Chrome on some Android devices;
- cjk, emoji: Noto Sans and Serif CJK and Noto Color Emoji alone (a macOS or Windows identity's CJK and emoji
  substitutes, font_presets.SIMILAR);
- desktop: the Linux desktop preset's open families (Liberation 2.1.5, DejaVu 2.37, Noto Sans, Noto Sans Mono and Noto
  Serif) and its CJK and emoji fonts;
- scripts: AOSP's Noto Sans Armenian, Myanmar, Syriac, Thaana, NKo, Javanese and Tifinagh (SCRIPT_FONTS), the open
  families macOS and Windows draw those scripts with.
Rerun to move to a newer AOSP tag or upstream release (the files are downloaded once to hash them):
    python3 -I scripts/open_fonts_manifest.py
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend/lds/devicelab/open_fonts.json"
FONTS_XML = ROOT / "backend/lds/runtime/browser/android_fonts"
TAG = "android-16.0.0_r1"
AOSP = "https://android.googlesource.com"
REPOS = ("platform/external/noto-fonts", "platform/external/roboto-fonts", "platform/external/roboto-flex-fonts",
         "platform/external/google-fonts/carrois-gothic-sc", "platform/external/google-fonts/coming-soon",
         "platform/external/google-fonts/cutive-mono", "platform/external/google-fonts/dancing-script",
         "platform/external/google-fonts/source-sans-pro", "platform/frameworks/base")  # fmt: skip
# two versions in one directory: the one Android.bp builds (its defaultVersion)
VERSION = {"notosanshebrew": "1.04", "notosanskhmer": "1.901"}
LICENSE_NAMES = ("NOTICE", "LICENSE", "LICENSE_OFL", "OFL.txt", "LICENSE.txt")
EMOJI_TAG = "v2.051"  # googlefonts/noto-emoji's newest release with fonts/ (2025-09-15)
EMOJI = f"https://raw.githubusercontent.com/googlefonts/noto-emoji/{EMOJI_TAG}/fonts"
EMOJI_3D_TAG = "v2026-09-24-unicode18_0"
# earlier pins of a file name (lds.devicelab.open_fonts.fetch swaps such a library file for the new one): CBDT emoji
REPLACES = {"NotoColorEmoji.ttf": {"replaces": ["72a635cb3d2f3524c51620cdde406b217204e8a6a06c6a096ff8ed4b5fd6e27b"]}}
GOOGLE_FONTS = "https://raw.githubusercontent.com/google/fonts/5026800714d07231937d92eb4cceabf06e05d74e/ofl"
LIBERATION = "https://github.com/liberationfonts/liberation-fonts/files/7261482/liberation-fonts-ttf-2.1.5.tar.gz"
DEJAVU = "https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.tar.bz2"
CJK = ("NotoSansCJK-Regular.ttc", "NotoSerifCJK-Regular.ttc")
# scripts: the open Noto families macOS and Windows draw these scripts with (macOS ships Noto Sans Armenian, Myanmar,
# Syriac, Thaana, NKo, Javanese and Tifinagh itself) and a host often lacks (34 of 39 scripts on one Linux host)
SCRIPT_FONTS = ("NotoSansArmenian-", "NotoSansMyanmar-", "NotoSansSyriac", "NotoSansThaana-", "NotoSansNKo-",
                "NotoSansJavanese-", "NotoSansTifinagh-")  # fmt: skip


def get(url: str) -> bytes:
    """The URL's body; AOSP's gitiles answers 429 after some tens of requests: wait as it says, then again."""
    req = urllib.request.Request(url, headers={"User-Agent": "lds-build"})  # noqa: S310 - the https sources above
    for attempt in range(12):
        try:
            with urllib.request.urlopen(req, timeout=600) as r:  # noqa: S310
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or attempt == 11:
                raise
            time.sleep(float(e.headers.get("Retry-After") or 15 * (attempt + 1)))
    raise AssertionError("unreachable")


def aosp_url(repo: str, path: str) -> str:
    return f"{AOSP}/{repo}/+/refs/tags/{TAG}/{path}?format=TEXT"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wanted() -> list[str]:
    names = set()
    for xml in sorted(FONTS_XML.glob("android-*.xml")):
        for font in ET.parse(xml).getroot().iter("font"):  # noqa: S314 - this repository's own fonts.xml files
            names.add((font.text or "").strip())
    return sorted(n for n in names if n)


def main() -> None:
    files, licenses, by_blob = [], {}, {}

    def license_of(key: str, url: str, data: bytes, **extra: str) -> str:
        licenses.setdefault(key, {"url": url, **extra, "sha256": sha(data)})
        return key

    names = set(wanted())
    for repo in REPOS:
        sub = "data/fonts" if repo.endswith("frameworks/base") else ""
        tree = json.loads(get(f"{AOSP}/{repo}/+/refs/tags/{TAG}/{sub}?format=JSON&recursive=1")[4:])["entries"]
        blobs = {(f"{sub}/" if sub else "") + e["name"]: e["id"] for e in tree if e["type"] == "blob"}
        paths = set(blobs)
        for path in sorted(paths):
            name = path.rsplit("/", 1)[-1]
            parts = path.split("/")
            if name not in names or (parts[0] in VERSION and VERSION[parts[0]] not in parts):
                continue
            folder = path.rsplit("/", 1)[0] if "/" in path else ""
            near = [f"{d}/{n}" if d else n for d in (folder, parts[0] if len(parts) > 2 else "", "") for n in
                    LICENSE_NAMES if (f"{d}/{n}" if d else n) in paths]  # fmt: skip
            data = base64.b64decode(get(aosp_url(repo, path)))
            lic = near[0]
            key = by_blob.get(blobs[lic]) or f"{repo.rsplit('/', 1)[-1]}-{lic.replace('/', '-')}.txt"
            if key not in licenses:  # one file per distinct licence text (most Noto NOTICE files are the same)
                license_of(key, aosp_url(repo, lic), base64.b64decode(get(aosp_url(repo, lic))), encoding="base64")
                by_blob[blobs[lic]] = key
            sets = ["android", *(["cjk", "desktop"] if name in CJK else ["desktop"] if name.startswith("NotoSerif-")
                                 else []), *(["scripts"] if name.startswith(SCRIPT_FONTS) else [])]  # fmt: skip
            files.append({"name": name, "url": aosp_url(repo, path), "encoding": "base64", "sha256": sha(data),
                          "size": len(data), "license": key, "sets": sets})  # fmt: skip
            names.discard(name)
            print(len(files), name, len(data), flush=True)
    lic = get(f"{EMOJI}/LICENSE")
    key = license_of("noto-emoji-LICENSE.txt", f"{EMOJI}/LICENSE", lic)
    # Android 13+'s NotoColorEmoji.ttf is the COLRv1 build without flags (fonts.xml's CBDT one is
    # NotoColorEmojiLegacy.ttf, ignore="true"); its flags are NotoColorEmojiFlags.ttf's CBDT bitmaps (a Pixel 9a's
    # emoji_metrics: both exactly)
    for name, source in (("NotoColorEmoji.ttf", "Noto-COLRv1-noflags.ttf"),
                         ("NotoColorEmojiFlags.ttf", "NotoColorEmoji-flagsonly.ttf")):
        data = get(f"{EMOJI}/{source}")
        files.append({"name": name, "url": f"{EMOJI}/{source}", "sha256": sha(data), "size": len(data),
                      "license": key, "sets": ["android", "emoji", "desktop"], **REPLACES.get(name, {})})  # fmt: skip
        names.discard(name)
    # Chrome can get the complete 3D font (including flags) from Google Play services. The raw
    # GitHub URL holds only a Git LFS pointer. The 3D release has the same OFL as the 2D fonts.
    name = "Noto-3D-192.ttf"
    path = f"googlefonts/noto-emoji/{EMOJI_3D_TAG}/3D/fonts"
    assert get(f"https://raw.githubusercontent.com/{path}/LICENSE") == lic
    url = f"https://media.githubusercontent.com/media/{path}/{name}"
    data = get(url)
    files.append({"name": name, "url": url, "sha256": sha(data), "size": len(data), "license": key,
                  "sets": ["emoji-3d"]})  # fmt: skip
    for family, file, name in (("notosans", "NotoSans[wdth,wght].ttf", "NotoSans-VF.ttf"),
                               ("notosans", "NotoSans-Italic[wdth,wght].ttf", "NotoSans-Italic-VF.ttf"),
                               ("notosansmono", "NotoSansMono[wdth,wght].ttf", "NotoSansMono-VF.ttf")):  # fmt: skip
        url = f"{GOOGLE_FONTS}/{family}/{urllib.parse.quote(file)}"
        data = get(url)
        key = license_of(f"google-fonts-{family}-OFL.txt", f"{GOOGLE_FONTS}/{family}/OFL.txt",
                         get(f"{GOOGLE_FONTS}/{family}/OFL.txt"))  # fmt: skip
        files.append({"name": name, "url": url, "sha256": sha(data), "size": len(data), "license": key,
                      "sets": ["desktop"]})  # fmt: skip
    for url, keep, lic_name in ((LIBERATION, "Liberation", "LICENSE"), (DEJAVU, "DejaVu", "LICENSE")):
        archive = get(url)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tar:
            members = {m.name: m for m in tar.getmembers() if m.isfile()}

            def read(path: str, tar: tarfile.TarFile = tar, members: dict = members) -> bytes:
                f = tar.extractfile(members[path])
                assert f is not None
                return f.read()

            lic_path = next(p for p in members if p.endswith("/" + lic_name))
            key = license_of(f"{keep.lower()}-{lic_name}.txt", url, read(lic_path), archive_sha256=sha(archive),
                             member=lic_path)  # fmt: skip
            for path in sorted(members):
                name = path.rsplit("/", 1)[-1]
                if not (name.startswith(keep) and name.endswith(".ttf")) or "ExtraLight" in name:
                    continue
                if keep == "DejaVu" and ("Condensed" in name or name.startswith("DejaVuMathTeX")):
                    continue  # the preset's DejaVu Sans, Sans Mono and Serif: not the condensed or TeX faces
                data = read(path)
                files.append({"name": name, "url": url, "archive_sha256": sha(archive), "member": path,
                              "sha256": sha(data), "size": len(data), "license": key, "sets": ["desktop"]})  # fmt: skip
    doc = {
        "comment": "Written by scripts/open_fonts_manifest.py; lds.devicelab.open_fonts downloads and checks them",
        "aosp_tag": TAG,
        "not_available": sorted(names),  # fonts.xml names no source here has
        "licenses": licenses,
        "fonts": files,
    }
    OUT.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print("wrote", OUT, len(files), "fonts", sum(f["size"] for f in files) >> 20, "MiB; not available:", sorted(names))


if __name__ == "__main__":
    main()
