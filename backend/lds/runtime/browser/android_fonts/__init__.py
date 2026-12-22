"""Android's fonts on a Linux host: the profile's fontconfig built from the device release's
fonts.xml (AOSP frameworks/base/data/fonts/fonts.xml of the <release>-release branch, Apache-2.0, in this directory;
Android 17 ships Android 16's file unchanged), as Chrome on Android reads it through Skia's SkFontMgr_Android.

Pages see the families by the names fonts.xml gives them ("sans-serif", "serif", "monospace", ...) and its aliases
("arial", "times new roman", "sans-serif-light" with its weight, ...), never by a font's own family name ("Roboto"
does not match in CSS on Android either: Skia's SkFontMgr_Android knows only fonts.xml's names, and those a vendor
adds: VENDOR_ALIASES). local() finds a face
by the English full or PostScript name of the device's own file (Chrome's FontUniqueNameLookup indexes every face of
/system/fonts that way), so each face here carries the names of the file that release installs (names.json, from
AOSP: Android 17's Noto Sans Hebrew is "Noto Sans Hebrew Regular", not the older file's "Noto Sans Hebrew"), not
those of the host's copy, and a variable font's named instances none. A character no family has
falls back through fonts.xml's fallback families in file order, those tagged with the text's language first, as
Skia's onMatchFamilyStyleCharacter does; the compact variants come last (Skia tries the elegant ones first). That
is fontconfig's approximation; a build with patch 0053 gets the families in Skia's order (`chain`,
--lds-font-fallback) and Blink picks as Skia does. The fontconfig is closed: only these fonts, no /etc/fonts rules
and no other font of this host.

LDS ships no font files. A fonts.xml font is taken from the font library, else from this host's font directories:
the file of the same name (the device's own file, pulled from /system/fonts, or AOSP's), else a face of the same
family, weight and style (an open static file of that family, e.g. Roboto-Bold.ttf for Roboto at weight 700)."""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from lds.platform import fontconfig as platform_fc

DIR = Path(__file__).resolve().parent
RELEASES = (13, 14, 15, 16, 17)
XML = {17: 16}  # Android 17 ships Android 16's fonts.xml unchanged (its files differ: names.json)
SYSTEM_DIRS = platform_fc.SYSTEM_FONT_DIRS
FONT_EXTS = (".ttf", ".otf", ".ttc")
# fontconfig weights of the OpenType ones fonts.xml names (FcWeightFromOpenType)
FC_WEIGHT = {100: 0, 200: 40, 300: 50, 400: 80, 500: 100, 600: 180, 700: 200, 800: 205, 900: 210}
# Blink asks fontconfig for "sans" as its last resort (font_cache_skia.cc); Android's default family is sans-serif
EXTRA_ALIASES = {"sans": "sans-serif"}
# Blink passes the text's locale (e.g. "zh-CN"); fonts.xml tags Han fonts by script: the locales that select them
HAN = {"zh-hans": ("zh-cn", "zh-sg", "zh-hans"), "zh-hant": ("zh-tw", "zh-hk", "zh-mo", "zh-hant")}


@dataclass(frozen=True)
class Font:
    file: str
    weight: int
    italic: bool
    index: int
    fallback_for: str
    width: int  # the wdth axis value fonts.xml sets (100 unless condensed)


@dataclass(frozen=True)
class Family:
    names: tuple[str, ...]  # empty: a fallback family
    langs: tuple[str, ...]
    variant: str
    fonts: tuple[Font, ...]


@dataclass(frozen=True)
class Alias:
    name: str
    to: str
    weight: int | None


def release_for(platform_version: str | None, model: str = "") -> int:
    """The fonts.xml of an Android version ("17.0.0" -> 16: the newest at or below it, the newest for a later one). With
    the reduced User-Agent's hints (model "K", version 10.0.0: Vanadium's) the version is not the device's: the newest
    (not Android 13's fonts.xml for an Android 17 phone; Vanadium ships with GrapheneOS, which is current)."""
    # shortcut: the newest release for reduced hints, not the one the capture's fonts tell; pick by fonts.families
    # once a reduced-hints device of an older release is captured
    m = re.match(r"\d+", platform_version or "") if model != "K" else None
    major = int(m[0]) if m else RELEASES[-1]
    return max([r for r in RELEASES if r <= major], default=RELEASES[0])


@functools.cache
def parse(release: int) -> tuple[tuple[Family, ...], tuple[Alias, ...]]:
    xml = DIR / f"android-{XML.get(release, release)}.xml"
    root = ET.parse(xml).getroot()  # noqa: S314 - LDS's own copy of AOSP's file
    families: list[Family] = []
    for fam in root.iter("family"):
        fonts = []
        for f in fam.iter("font"):
            axes = {a.get("tag"): a.get("stylevalue") for a in f.iter("axis")}
            fonts.append(
                Font(
                    file=(f.text or "").strip(),
                    weight=int(f.get("weight", "400")),
                    italic=f.get("style") == "italic",
                    index=int(f.get("index", "0")),
                    fallback_for=f.get("fallbackFor", ""),
                    width=int(float(axes.get("wdth") or 100)),
                )
            )
        names = tuple(n for n in [fam.get("name")] if n)
        langs = tuple(x for x in (fam.get("lang") or "").split(",") if x)
        families.append(Family(names, langs, fam.get("variant", ""), tuple(fonts)))
    aliases = tuple(
        Alias(a.get("name", ""), a.get("to", ""), int(w) if (w := a.get("weight")) else None)
        for a in root.iter("alias")
    )
    return tuple(families), aliases


@functools.cache
def _names() -> dict[str, dict[str, list[list[str]]]]:
    return json.loads((DIR / "names.json").read_text(encoding="utf-8"))["names"]  # type: ignore[no-any-return]


@functools.cache
def aosp_sha256() -> frozenset[str]:
    """The SHA-256 of every font file of AOSP's releases names.json covers: a library's copy of one is LDS's (an
    earlier fetch), never a device's own (fonts.lds_made)."""
    return frozenset(json.loads((DIR / "names.json").read_text(encoding="utf-8")).get("aosp_sha256", []))


@functools.cache
def device_names(release: int) -> dict[str, list[list[str]]]:
    """file -> [full name, PostScript name] of each face, as `release` installs the file (names.json): what Chrome on
    Android's local() finds of it."""
    out = {}
    for f, by in _names().items():
        if older := [r for r in map(int, by) if r <= release]:  # an entry holds from its release on
            out[f] = by[str(max(older))]
    return out


def family_of_file(font: Font) -> str:
    """The family name a fonts.xml file has inside (NotoSansThai-Regular.ttf: "Noto Sans Thai"), for finding an open
    file of that family when the library lacks the file itself."""
    stem = font.file.rsplit(".", 1)[0].split("-")[0]
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", stem)
    if stem == "NotoSansCJK" or stem == "NotoSerifCJK":
        name += " " + ("JP", "KR", "SC", "TC", "HK")[font.index % 5]
    return name + (" Condensed" if font.width < 100 else "")


def _key(name: str) -> str:
    return "".join(name.split()).casefold()  # fontconfig compares family names ignoring case and blanks


# A font file this host has: {"path", "faces": [{"index", "family", "weight", "italic", "ps", "full", "library"}]}
# (fc-query; "library": a file of the font library).
Catalog = dict[str, list[dict[str, Any]]]


def _query(path: Path) -> list[dict[str, Any]]:
    try:
        st = path.stat()
    except OSError:
        return []
    return _faces(str(path), st.st_mtime_ns, st.st_size)


def _weight(text: str) -> float:
    """fc-query's weight: a number, or a variable font's range "[lo hi]" (a Mac's SF: "[0 215]"), its regular where
    the range has it."""
    nums = [float(x) for x in text.strip("[]").split()] or [80.0]
    return min(max(80.0, min(nums)), max(nums))


@functools.lru_cache(maxsize=4096)
def _faces(path: str, _mtime_ns: int, _size: int) -> list[dict[str, Any]]:
    """fc-query's faces of a file, once per version of it."""
    out = platform_fc.query(path, "%{index}|%{weight}|%{slant}|%{postscriptname}|%{fullname}|%{family[0]}\n")
    faces = []
    for line in out.splitlines():
        index, weight, slant, ps, full, family = [*line.split("|", 5), "", "", "", "", "", ""][:6]
        if family and index.isdigit():
            w = _weight(weight)
            ot = min(FC_WEIGHT, key=lambda k: abs(FC_WEIGHT[k] - w))
            faces.append({"index": int(index), "family": family, "weight": ot, "italic": slant not in ("", "0"),
                          "ps": ps, "full": full.split(",") if full else []})  # fmt: skip
    return faces


def catalog(release: int, library: Path | None, extra_dirs: tuple[str, ...] = SYSTEM_DIRS) -> Catalog:
    """The candidate files for `release`: every file of the font library but another OS's (a Mac's or Windows'
    Roboto never stands in for Android's: fonts.foreign_files), and the files of this host's font directories named
    like a fonts.xml file or starting with one's family stem. Keyed by path; blocking (fc-query)."""
    from lds.devicelab.fonts import foreign_files, lds_made  # not at the top: lds.devicelab imports this module

    families, _ = parse(release)
    files = {f.file for fam in families for f in fam.fonts}
    stems = {f.split("-")[0].split(".")[0] for f in files}
    paths: list[Path] = []
    made: dict[str, str] = {}
    if library and library.is_dir():
        foreign = set(foreign_files(library, "android"))
        paths += sorted(p for p in library.iterdir() if p.is_file() and p.suffix.lower() in FONT_EXTS
                        and p not in foreign)  # fmt: skip
        made = lds_made(library)
    own = set(paths)
    for d in extra_dirs:
        for dirpath, _dirs, names in os.walk(Path(d).expanduser()):
            for n in sorted(names):
                if n.lower().endswith(FONT_EXTS) and (n in files or n.split("-")[0].split(".")[0] in stems):
                    paths.append(Path(dirpath) / n)
    return {
        str(p): [{**f, "library": True, "lds": p.name in made} for f in faces] if p in own else faces
        for p in paths
        if (faces := _query(p))
    }


def _pick(font: Font, cat: Catalog) -> tuple[str, int] | None:
    """(path, face index) for a fonts.xml font: the file of that name (library first: `cat` lists it first) when it
    is variable or has the font's weight and style; else a face of the file's family with that weight and style;
    else the file of that name anyway."""
    named = []
    for path, faces in cat.items():
        base = [f for f in faces if f["index"] & 0xFFFF == font.index] if Path(path).name == font.file else []
        if base:
            named.append(path)
            variable = any(f["index"] >> 16 for f in base)
            if variable or any(f["weight"] == font.weight and f["italic"] == font.italic for f in base):
                return path, font.index
    want = _key(family_of_file(font))
    for path, faces in cat.items():
        for f in faces:
            if (
                f["index"] >> 16 == 0
                and _key(f["family"]) == want
                and (f["weight"], f["italic"])
                == (
                    font.weight,
                    font.italic,
                )
            ):
                return path, f["index"]
    return (named[0], font.index) if named else None


@dataclass
class AndroidFonts:
    release: int
    faces: dict[tuple[str, int], list[str]]  # (path, index) -> the family names pages know it by
    names: list[str]  # the fonts.xml family names with a font (pages can use them)
    aliases: dict[str, str]  # alias -> fonts.xml family (with a font)
    alias_weights: dict[str, int]
    fallback: list[str]  # synthetic family names of the fallback families, in Skia's order
    by_lang: dict[str, list[str]]  # fontconfig lang -> fallback families tagged with it, in file order
    missing: list[str]  # fonts.xml files with no file or face here
    # every family with a font here in Skia's order: [name, fallbackFor (None: a named family), langs, elegant]
    chain: list[list[Any]] = field(default_factory=list)
    # (path, index) -> [full name, PostScript name] of the device's file it stands for (device_names): local()'s
    local: dict[tuple[str, int], list[list[str]]] = field(default_factory=dict)

    @property
    def families(self) -> list[str]:
        return sorted({*self.names, *self.aliases})


def _devices_own(font: Font, pick: tuple[str, int], cat: Catalog) -> bool:
    """Whether the picked face is the device's own file (adb pull /system/fonts into the font library: ANDROID_FILES):
    a library file named as fonts.xml names it whose names are no AOSP release's of that file (a vendor's own build,
    Samsung's) that the user put there: a file LDS put there itself (lds fonts fetch, an import or copy of this host's
    fonts: the library's provenance record) is never the device's. It keeps its own names; AOSP's copies (another
    release's version), this host's files and stand-ins of another name take the release's."""
    path, index = pick
    if Path(path).name != font.file or any(f.get("lds") for f in cat.get(path, [])):
        return False
    aosp = {tuple(by[index]) for by in _names().get(font.file, {}).values() if index < len(by)}
    faces = [f for f in cat.get(path, []) if f["index"] == index and f.get("library") and f["ps"]]
    return bool(faces) and not any((full, f["ps"]) in aosp for f in faces for full in f["full"])


def resolve(release: int, cat: Catalog, *, emoji_3d: Path | None = None) -> AndroidFonts:
    """Which file renders each fonts.xml font here, and under which names (pure: `cat` from catalog())."""
    families, aliases = parse(release)
    device = device_names(release)
    # the font of each file (and face) whose pick takes the file's names: its regular (a variable file's weights may
    # each be another static file here; local() finds the device file's default instance)
    regular: dict[tuple[str, int], Font] = {}
    for f in (f for fam in families for f in fam.fonts):
        r = regular.setdefault((f.file, f.index), f)
        if (f.italic, abs(f.weight - 400)) < (r.italic, abs(r.weight - 400)):
            regular[(f.file, f.index)] = f
    faces: dict[tuple[str, int], list[str]] = {}
    local: dict[tuple[str, int], list[list[str]]] = {}
    names: list[str] = []
    fallback_main: list[str] = []
    fallback_last: list[str] = []  # compact variants and fallbackFor fonts: Skia's later passes
    by_lang: dict[str, list[str]] = {}
    chain: list[list[Any]] = []
    missing: set[str] = set()
    for i, fam in enumerate(families):
        groups: dict[str, list[Font]] = {}
        for f in fam.fonts:
            groups.setdefault(f.fallback_for if not fam.names else "", []).append(f)
        for sub, fonts in sorted(groups.items(), key=lambda g: g[0] != ""):  # Skia: the family, then its splits
            name = fam.names[0] if fam.names else f"{i:02x}{'-' + sub if sub else ''}##fallback"
            got = False
            for f in fonts:
                # Chrome's GMS Core override for Noto Color Emoji. The complete 3D font
                # includes flags. Keep fonts.xml's family order and local() names.
                pick = (str(emoji_3d), 0) if emoji_3d and f.file == "NotoColorEmoji.ttf" else _pick(f, cat)
                if pick is None:
                    missing.add(f.file)
                    continue
                got = True
                fams = faces.setdefault(pick, [])
                if name not in fams:
                    fams.append(name)
                own = device.get(f.file, [])[f.index : f.index + 1]
                takes = own and regular[(f.file, f.index)] == f and not _devices_own(f, pick, cat)
                if takes and own[0] not in local.setdefault(pick, []):
                    local[pick] += own
            if not got:
                continue
            chain.append([name, None if fam.names else sub, list(fam.langs), fam.variant != "compact"])
            if fam.names:
                names.append(name)
                continue
            (fallback_last if sub or fam.variant == "compact" else fallback_main).append(name)
            for lang in fam.langs:
                for key in HAN.get(lang.casefold(), (lang.casefold(),)):
                    by_lang.setdefault(key, []).append(name)
    have = set(names)
    # a named family without any font here renders as sans-serif (the report lists its missing files), as does an
    # alias of one: else fontconfig's best match, any fallback font, would stand in for "monospace"
    stand_in = {n: "sans-serif" for fam in families for n in fam.names if n not in have} if "sans-serif" in have else {}
    alias_to = {a.name: a.to if a.to in have else stand_in[a.to] for a in aliases if a.to in have or a.to in stand_in}
    alias_to.update({**stand_in, **{k: v for k, v in EXTRA_ALIASES.items() if v in have}})
    weights = {a.name: a.weight for a in aliases if a.name in alias_to and a.weight}
    picked = {Path(p).name for p, _ in faces}
    return AndroidFonts(
        release=release,
        faces=faces,
        names=names,
        aliases=alias_to,
        alias_weights=weights,
        fallback=[*fallback_main, *fallback_last],
        by_lang=by_lang,
        missing=sorted(missing - picked),
        chain=chain,
        local=local,
    )


# The capture page has tried these weight aliases and Noto names since its 554-family probe. Other names
# (including other weights) can be absent from a capture simply because the page did not try them.
PROBED_WEIGHTS = {"sans-serif-light", "sans-serif-medium", "sans-serif-thin"}
PROBED_NOTO = {
    "Noto Sans " + script
    for script in (
        "Adlam", "Armenian", "Bengali", "CJK JP", "CJK KR", "CJK SC", "CJK TC", "Devanagari", "Ethiopic",
        "Georgian", "Gujarati", "Gurmukhi", "Hebrew", "Kannada", "Khmer", "Lao", "Malayalam", "Myanmar",
        "Sinhala", "Tamil", "Telugu", "Thai",
    )
}  # fmt: skip


# Family names a vendor's own font configuration adds to fonts.xml's, and what they draw (a Pixel's "Roboto")
VENDOR_ALIASES = {"Roboto": "sans-serif"}


def for_probe(fonts: AndroidFonts, probe: list[str] | None) -> AndroidFonts:
    """Refine AOSP's defaults with the device's measured names. Vendors ship different Noto versions even on
    the same Android release. Only change the regular face's full name between the two spellings local() can
    distinguish. Keep the PostScript names, the device's own files, and the fallback chain intact."""
    if probe is None:
        return fonts
    absent = PROBED_WEIGHTS.difference(probe)

    def name(full: str) -> str:
        family = full.removesuffix(" Regular")
        if family not in PROBED_NOTO:
            return full
        return family if family in probe else family + " Regular"

    return replace(
        fonts,
        aliases={k: v for k, v in fonts.aliases.items() if k not in absent}
        | {k: to for k, to in VENDOR_ALIASES.items() if k in probe and to in fonts.names},
        alias_weights={k: w for k, w in fonts.alias_weights.items() if k not in absent},
        local={face: [[name(full), ps] for full, ps in pairs] for face, pairs in fonts.local.items()},
    )


def fallback_switch(fonts: AndroidFonts) -> str:
    """--lds-font-fallback's value (patch 0053): the chain, for Chrome on Android's character fallback."""
    return base64.b64encode(json.dumps(fonts.chain, separators=(",", ":")).encode()).decode()


def fontconfig(fonts: AndroidFonts, root: Path) -> str:
    """The profile's closed fontconfig: `root`/android holds a link to each font file (only these are scanned),
    `root`/cache its cache (the scan rules rename families: a cache of another configuration would not do)."""
    root = root.resolve()  # fontconfig matches the scan rules against the absolute paths it scans
    links = root / "android"
    shutil.rmtree(links, ignore_errors=True)
    links.mkdir(parents=True, mode=0o700)
    by_path: dict[str, list[tuple[int, list[str]]]] = {}
    for (path, index), fams in fonts.faces.items():
        by_path.setdefault(path, []).append((index, fams))
    # a named instance of a variable font has no name local() finds on Android (only each face's own are indexed)
    rules = [
        '  <match target="scan"><test name="namedinstance"><bool>true</bool></test>'
        '<edit name="fullname" mode="delete_all"/><edit name="postscriptname" mode="delete_all"/></match>\n'
    ]
    for n, (path, entries) in enumerate(sorted(by_path.items())):
        link = links / f"{n:03d}-{Path(path).name}"
        try:
            link.symlink_to(path)
        except OSError:  # Windows without the symlink right: a hard link (one volume), else a copy
            try:
                os.link(path, link)
            except OSError:
                shutil.copyfile(path, link)
        for index, fams in entries:
            test = f'<test name="file"><string>{escape(str(link))}</string></test>'  # as fontconfig names it
            if len(entries) > 1 or index:
                test += f'<test name="index"><int>{index}</int></test>'
            values = "".join(f"<string>{escape(f)}</string>" for f in fams)
            rules.append(
                f'  <match target="scan">{test}<edit name="family" mode="assign_replace">{values}</edit></match>\n'
            )
            if own := fonts.local.get((path, index)):  # the device file's names, not this copy's (names.json)
                face = f'<test name="file"><string>{escape(str(link))}</string></test>'
                face += f'<test name="index"><int>{index}</int></test>'  # the face itself, none of its instances
                full, ps = ("".join(f"<string>{escape(x[i])}</string>" for x in own) for i in (0, 1))
                rules.append(
                    f'  <match target="scan">{face}<edit name="fullname" mode="assign_replace">{full}</edit>'
                    f'<edit name="postscriptname" mode="assign_replace">{ps}</edit></match>\n'
                )
    for alias, to in fonts.aliases.items():
        weight = fonts.alias_weights.get(alias)
        edit = f'<edit name="weight" mode="assign"><int>{FC_WEIGHT[weight]}</int></edit>' if weight else ""
        rules.append(
            f'  <match target="pattern"><test name="family"><string>{escape(alias)}</string></test>'
            f'<edit name="family" mode="assign" binding="strong"><string>{escape(to)}</string></edit>{edit}</match>\n'
        )
    for lang, fams in fonts.by_lang.items():
        values = "".join(f"<string>{escape(f)}</string>" for f in fams)
        rules.append(
            f'  <match target="pattern"><test name="lang" compare="eq"><string>{escape(lang)}</string></test>'
            f'<edit name="family" mode="append_last" binding="strong">{values}</edit></match>\n'
        )
    if fonts.fallback:
        values = "".join(f"<string>{escape(f)}</string>" for f in fonts.fallback)
        rules.append(
            '  <match target="pattern"><edit name="family" mode="append_last" binding="strong">'
            f"{values}</edit></match>\n"
        )
    digest = hashlib.sha256("".join(rules).encode()).hexdigest()[:16]  # a cache per rule set
    return (
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n<fontconfig>\n'
        f"  <!-- Android {fonts.release} fonts.xml (LDS) -->\n"
        f"  <dir>{escape(str(links))}</dir>\n  <cachedir>{escape(str(root / ('cache-' + digest)))}</cachedir>\n"
        + "".join(rules)
        + "</fontconfig>\n"
    )


def resolve_all(library: Path | None) -> dict[int, AndroidFonts]:
    """Every release's fonts.xml over this host's files (the Device Lab picks the device's); blocking."""
    return {r: resolve(r, catalog(r, library)) for r in RELEASES}
