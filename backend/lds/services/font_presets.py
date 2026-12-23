"""Font sets like a default installation of an OS, for the profile editor (environment.fonts).

Approximate lists of the families such a system offers pages, not a capture of a real device (the Device Lab
captures one). LDS ships no font files: a family this machine lacks stays invisible to pages until its font is
installed or uploaded to the font library, which is the user's licence matter for Windows and Apple fonts."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from lds.devicelab.fonts import FontLibrary, installed_families
from lds.runtime.browser import android_fonts, emulation
from lds.schemas.environment import BrowserEnvironmentConfig, FontSet
from lds.services import chrome_ranges

# The open fonts of a Linux desktop (Debian/Ubuntu/Fedora install them by default): those the font library has are
# added at launch to a profile that keeps this host's identity when the host itself lacks them. Packages:
# fonts-dejavu-core, fonts-liberation, fonts-noto-core, fonts-noto-color-emoji.
LINUX_DESKTOP = [
    "DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif", "Liberation Mono", "Liberation Sans", "Liberation Serif",
    "Noto Color Emoji", "Noto Sans", "Noto Sans Mono", "Noto Serif",
]  # fmt: skip
LINUX_DESKTOP_HINT = (
    "install fonts-dejavu-core, fonts-liberation, fonts-noto-core and fonts-noto-color-emoji, or upload their files "
    "to the font library (Device Lab → Font library)"
)

# In preference order within each family. These are the related families in
# Fontconfig's 30-metric-aliases.conf; ordinary generic fallback is not a metric match.
METRIC_FAMILIES = (
    ("Arial", "Liberation Sans", "Arimo", "Albany", "Albany AMT"),
    ("Arial Narrow", "Liberation Sans Narrow"),
    ("Times New Roman", "Liberation Serif", "Tinos", "Thorndale", "Thorndale AMT"),
    ("Courier New", "Liberation Mono", "Cousine", "Cumberland", "Cumberland AMT"),
    ("Calibri", "Carlito"),
    ("Cambria", "Caladea"),
    ("Georgia", "Gelasio"),
    ("Helvetica", "Nimbus Sans", "Nimbus Sans L", "TeX Gyre Heros"),
    ("Helvetica Narrow", "Nimbus Sans Narrow", "TeX Gyre Heros Cn"),
    ("Times", "Nimbus Roman", "Nimbus Roman No9 L", "TeX Gyre Termes"),
    ("Courier", "Nimbus Mono PS", "Nimbus Mono L", "TeX Gyre Cursor"),
    ("Palatino", "Palatino Linotype", "P052", "TeX Gyre Pagella"),
    ("ITC Bookman", "Bookman Old Style", "URW Bookman", "TeX Gyre Bonum"),
    ("ITC Avant Garde Gothic", "URW Gothic", "TeX Gyre Adventor"),
    ("New Century Schoolbook", "Century Schoolbook", "C059", "TeX Gyre Schola"),
)


def font_key(name: str) -> str:
    return "".join(name.split()).casefold()  # Fontconfig matches names without case or blanks


# Fontconfig's "accept the other group as fallback" in the same file: the PostScript and Microsoft designs share
# their advance widths, so with no member of a group installed its names take the other group's family.
OTHER_GROUP = {
    "Helvetica": "Arial", "Arial": "Helvetica", "Helvetica Narrow": "Arial Narrow", "Arial Narrow": "Helvetica Narrow",
    "Times": "Times New Roman", "Times New Roman": "Times", "Courier": "Courier New", "Courier New": "Courier",
}  # fmt: skip


def metric_substitutions(available: set[str]) -> dict[str, str]:
    """Return a known compatible family for each missing name in the metric families."""
    installed = {font_key(f): f for f in sorted(available)}
    groups = {g[0]: g for g in METRIC_FAMILIES}

    def pick(group: tuple[str, ...]) -> str | None:
        return next((installed[font_key(f)] for f in group if font_key(f) in installed), None)

    result: dict[str, str] = {}
    for group in METRIC_FAMILIES:
        replacement = pick(group) or pick(groups.get(OTHER_GROUP.get(group[0], ""), ()))
        if replacement:
            result.update({f: replacement for f in group if font_key(f) not in installed})
    return result


# Fonts measured as present with named substitutes: a device family no open font reproduces is drawn by a stand-in its
# set already uses (LATIN_KINDS), a
# script's family by the first installed open family of its script, so a page's width probe finds the device's family
# and its text keeps its script; the glyphs are not the device's, and the report names each substitute (accuracy
# plausible). Kinds list open families in preference order.
SIMILAR: dict[str, tuple[str, ...]] = {
    "sans": ("Liberation Sans", "Arimo", "Nimbus Sans", "TeX Gyre Heros", "DejaVu Sans", "Noto Sans", "FreeSans"),
    "humanist": ("DejaVu Sans", "Bitstream Vera Sans", "Noto Sans", "Open Sans", "Liberation Sans"),
    "geometric": ("URW Gothic", "TeX Gyre Adventor", "Liberation Sans"),
    "serif": ("Liberation Serif", "Tinos", "Nimbus Roman", "TeX Gyre Termes", "DejaVu Serif", "Noto Serif",
              "FreeSerif"),
    "oldstyle": ("P052", "TeX Gyre Pagella", "URW Palladio L", "Liberation Serif"),
    "mono": ("DejaVu Sans Mono", "Bitstream Vera Sans Mono", "Liberation Mono", "Cousine", "Nimbus Mono PS",
             "Noto Sans Mono", "FreeMono"),
    "script": ("Z003", "TeX Gyre Chorus", "URW Chancery L"),
    "symbol": ("Standard Symbols PS", "Noto Sans Symbols", "Noto Sans Symbols 2", "OpenSymbol", "Symbola"),
    "dingbats": ("D050000L", "Noto Sans Symbols 2", "OpenSymbol", "Symbola"),
    "emoji": ("Noto Color Emoji", "Noto Emoji", "Symbola"),
    "jp": ("Noto Sans CJK JP", "Source Han Sans JP", "IPAGothic", "TakaoGothic", "VL Gothic"),
    "jp-serif": ("Noto Serif CJK JP", "Source Han Serif JP", "IPAMincho"),
    "sc": ("Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Droid Sans Fallback"),
    "sc-serif": ("Noto Serif CJK SC", "Source Han Serif SC", "AR PL UMing CN"),
    "tc": ("Noto Sans CJK TC", "Source Han Sans TC"),
    "hk": ("Noto Sans CJK HK", "Noto Sans CJK TC"),
    "tc-serif": ("Noto Serif CJK TC", "AR PL UMing TW"),
    "kr": ("Noto Sans CJK KR", "Source Han Sans KR", "NanumGothic", "UnDotum", "Baekmuk Gulim"),
    "kr-serif": ("Noto Serif CJK KR", "NanumMyeongjo", "UnBatang"),
    "cjk": ("Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans CJK TC", "Noto Sans CJK KR", "Source Han Sans",
            "Droid Sans Fallback", "WenQuanYi Micro Hei"),
    "arabic": ("Noto Naskh Arabic", "Noto Sans Arabic", "Noto Kufi Arabic"),
    "urdu": ("Noto Nastaliq Urdu", "Noto Naskh Arabic", "Noto Sans Arabic"),
    "hebrew": ("Noto Sans Hebrew", "Noto Serif Hebrew"),
    "thai": ("Noto Sans Thai", "Noto Sans Thai Looped", "Loma", "Garuda", "Tlwg Typo"),
    "devanagari": ("Noto Sans Devanagari", "Lohit Devanagari"),
    "bengali": ("Noto Sans Bengali", "Lohit Bengali"),
    "tamil": ("Noto Sans Tamil", "Lohit Tamil"),
    "telugu": ("Noto Sans Telugu", "Lohit Telugu"),
    "kannada": ("Noto Sans Kannada", "Lohit Kannada"),
    "malayalam": ("Noto Sans Malayalam", "Lohit Malayalam"),
    "gujarati": ("Noto Sans Gujarati", "Lohit Gujarati"),
    "gurmukhi": ("Noto Sans Gurmukhi", "Lohit Gurmukhi"),
    "oriya": ("Noto Sans Oriya", "Lohit Odia"),
    "sinhala": ("Noto Sans Sinhala",),
    "lao": ("Noto Sans Lao",),
    "khmer": ("Noto Sans Khmer", "Khmer OS"),
    "myanmar": ("Noto Sans Myanmar", "Padauk"),
    "tibetan": ("Noto Serif Tibetan", "Noto Sans Tibetan"),
    "armenian": ("Noto Sans Armenian",),
    "georgian": ("Noto Sans Georgian",),
    "ethiopic": ("Noto Sans Ethiopic", "Abyssinica SIL"),
    "cherokee": ("Noto Sans Cherokee",),
    "canadian": ("Noto Sans Canadian Aboriginal",),
    "math": ("STIX Two Math", "Noto Sans Math", "DejaVu Math TeX Gyre", "Latin Modern Math"),
}  # fmt: skip
# A kind none of whose families is installed takes its parent's (a serif CJK family the sans one); every chain ends
# in sans, so a family is measured as present wherever this host has any Latin font, with its script's glyphs from
# fontconfig's fallback.
KIND_PARENT = {"humanist": "sans", "geometric": "sans", "oldstyle": "serif", "serif": "sans", "mono": "sans",
               "script": "serif", "dingbats": "symbol", "symbol": "sans", "emoji": "sans", "jp-serif": "jp",
               "sc-serif": "sc", "tc-serif": "tc", "hk": "tc", "tc": "sc", "kr-serif": "kr", "urdu": "arabic",
               "math": "serif", "jp": "cjk", "sc": "cjk", "kr": "cjk"}  # fmt: skip
# Families whose nearest open design is known (the same design or its direct ancestor), else their kind.
NEAREST: dict[str, tuple[str, ...]] = {
    "Menlo": ("DejaVu Sans Mono", "Bitstream Vera Sans Mono"),  # Menlo is derived from Bitstream Vera Sans Mono
    "Charter": ("Bitstream Charter", "Charis SIL"),  # Apple's Charter is Bitstream's design
    "Zapf Dingbats": ("D050000L",),  # URW's metric-compatible Dingbats
    "Symbol": ("Standard Symbols PS",),
    "Palatino Linotype": ("P052", "TeX Gyre Pagella"),
    "Book Antiqua": ("P052", "TeX Gyre Pagella"),
    "Century Gothic": ("URW Gothic", "TeX Gyre Adventor"),
    "Apple Chancery": ("Z003", "TeX Gyre Chorus"),
    "Monotype Corsiva": ("Z003", "TeX Gyre Chorus"),
    "STIXGeneral": ("STIX Two Text",),
    "Arial Unicode MS": ("Noto Sans", "DejaVu Sans"),
    # macOS 26 ships only Kefa III (KefaIII.ttf, its one family name) and still answers "Kefa" (a MacBook Air M4)
    "Kefa": ("Kefa III",),
    # Windows 10's icon font (holomdl2.ttf), which Windows Server lacks and a width probe does not find on a Windows 11
    # PC (not in the windows-11 preset): its successors' icons where a capture lists it
    "HoloLens MDL2 Assets": ("Segoe MDL2 Assets", "Segoe Fluent Icons"),
    # a Mac's /System/Library/Fonts has no PingFang file (macOS keeps it elsewhere): Heiti, which it
    # replaced in macOS 10.11, draws Latin too, so a width probe finds the name (Droid Sans Fallback draws no Latin)
    "PingFang SC": ("Heiti SC", "Hiragino Sans GB", "Noto Sans CJK SC"),
    "PingFang TC": ("Heiti TC", "Noto Sans CJK TC"),
    "PingFang HK": ("Heiti TC", "Noto Sans CJK HK"),
    # Windows' system-ui (Segoe UI: 147.86 px for a font-preferences test string at 16 px): Microsoft's
    # metric-compatible Selawik, else Arial's metrics (144.02; the humanist kind's DejaVu Sans 162, Noto Sans 155.7)
    **dict.fromkeys(("Segoe UI", "Segoe UI Variable"), ("Selawik", "Liberation Sans", "Arimo", "Arial", "Helvetica")),
}  # fmt: skip
# Names a device's CoreText answers with another family of its own (macOS 26: "Kefa" is Kefa III), which another
# macOS answers with none (27.2): the Cocoa port's aliases (mac/0038's LDS_FONT_ALIASES), its only ones
CORETEXT_NAMES: dict[str, str] = {"Kefa": "Kefa III"}
# The families a page can use by name that the system's own list, and so queryLocalFonts(), lacks. macOS: read on one
# Mac by both ways (26.7: Chrome's list and its probe; 27.3: Chrome's list and Safari's probe). Windows: the names it
# substitutes itself; the faces it lists as another family's style (Segoe UI Semibold) are WINDOWS_NAME_GROUPS'.
MAC_UNLISTED = ("Courier", "Hiragino Kaku Gothic ProN", "Kefa", "Noto Sans Adlam", "Noto Sans Armenian", "STIXGeneral",
                "Times")  # fmt: skip
MAC_UNLISTED_SINCE_27 = ("Noto Sans Myanmar", "Rockwell")
# Those of a Mac's families outside the capture page's probe (coretext_names.json "unprobed") that its list has
MAC_LISTED = frozenset((
    "Al Bayan", "Bangla MN", "Devanagari MT", "GB18030 Bitmap", "Gujarati MT", "Gurmukhi MT", "Gurmukhi Sangam MN",
    "ITF Devanagari Marathi", "Kannada MN", "Kefa III", "Khmer MN", "Lao MN", "Malayalam MN", "Mishafi Gold",
    "Myanmar MN", "Noto Sans Oriya", "Noto Sans Sunuwar", "Noto Serif Myanmar", "Oriya MN", "Sinhala MN", "Tamil MN",
    "Telugu MN",
))  # fmt: skip
MAC_LISTED_UNTIL_26 = frozenset(("Noto Sans Batak", "Noto Sans NKo", "Noto Sans Syriac", "Noto Sans Tagalog"))
WINDOWS_UNLISTED = ("Courier", "Helvetica", "Times")
LINUX_METRIC_NAMES = {
    "Liberation Sans": ("Arial", "Arimo", "Helvetica"),
    "Liberation Serif": ("Times New Roman", "Times", "Tinos"),
    "Liberation Mono": ("Courier New", "Courier", "Cousine"),
}
FAMILY_KIND: dict[str, str] = {
    **dict.fromkeys(("Lucida Grande", "Geneva", "Verdana", "Tahoma", "Segoe UI", "Segoe UI Variable", "Trebuchet MS",
                     "Lucida Sans", "Lucida Sans Unicode", "Microsoft Sans Serif", "MS Reference Sans Serif",
                     "Corbel", "Candara", "Calibri", "Aptos", "Gill Sans", "Gill Sans MT", "Optima", "Seravek",
                     "Skia", "Bahnschrift", "Ebrima", "Gadugi", "Nirmala UI", "Leelawadee UI"), "humanist"),
    **dict.fromkeys(("Futura", "Avenir", "Avenir Next", "Avenir Next Condensed", "Century Gothic", "Tw Cen MT",
                     "Gotham", "Galvji", "DIN Alternate", "DIN Condensed"), "geometric"),
    **dict.fromkeys(("Palatino", "Palatino Linotype", "Book Antiqua", "Hoefler Text", "Garamond", "Goudy Old Style",
                     "Cochin", "Baskerville", "Baskerville Old Face", "Big Caslon", "Perpetua", "Centaur",
                     "Iowan Old Style", "Bell MT", "Californian FB", "Calisto MT", "High Tower Text"), "oldstyle"),
    **dict.fromkeys(("Didot", "Bodoni 72", "Bodoni 72 Oldstyle", "Bodoni 72 Smallcaps", "Bodoni MT", "New York",
                     "Georgia", "Cambria", "Constantia", "Sitka Text", "Century", "Century Schoolbook", "Rockwell",
                     "Charter", "Athelas", "Superclarendon", "Sylfaen", "Lucida Bright", "Lucida Fax",
                     "Modern No. 20", "Elephant", "Footlight MT Light", "PT Serif", "PT Serif Caption",
                     "STIX Two Text", "STIXGeneral"), "serif"),
    **dict.fromkeys(("Menlo", "Monaco", "SF Mono", "Andale Mono", "Consolas", "Lucida Console",
                     "Lucida Sans Typewriter", "PT Mono", "Cascadia Code", "Cascadia Mono", "American Typewriter",
                     "OCR A Extended", "MingLiU-ExtB"), "mono"),
    **dict.fromkeys(("Apple Color Emoji", "Segoe UI Emoji"), "emoji"),
    **dict.fromkeys(("Apple Symbols", "Segoe UI Symbol", "Webdings", "Wingdings", "Wingdings 2", "Wingdings 3",
                     "Marlett", "MS Reference Specialty", "MS Outlook", "Segoe MDL2 Assets", "Segoe Fluent Icons",
                     "HoloLens MDL2 Assets", "Bodoni Ornaments", "Apple Braille"), "symbol"),
    **dict.fromkeys(("Cambria Math", "STIX Two Math"), "math"),
    **dict.fromkeys(("Hiragino Kaku Gothic ProN", "Hiragino Maru Gothic ProN", "Hiragino Sans", "YuGothic", "Yu Gothic",
                     "MS Gothic", "MS PGothic", "MS UI Gothic", "Meiryo", "Meiryo UI", "Osaka", "Klee",
                     "Tsukushi A Round Gothic", "Toppan Bunkyu Gothic"), "jp"),
    **dict.fromkeys(("Hiragino Mincho ProN", "YuMincho", "Yu Mincho", "MS Mincho"), "jp-serif"),
    **dict.fromkeys(("PingFang SC", "Heiti SC", "STHeiti", "Hiragino Sans GB", "Microsoft YaHei", "SimHei",
                     "KaiTi", "FangSong", "STKaiti", "STFangsong"), "sc"),
    **dict.fromkeys(("Songti SC", "STSong", "SimSun", "NSimSun"), "sc-serif"),
    **dict.fromkeys(("PingFang TC", "Heiti TC", "Microsoft JhengHei", "LiHei Pro", "Apple LiGothic"), "tc"),
    **dict.fromkeys(("Songti TC", "PMingLiU", "MingLiU", "LiSong Pro", "Apple LiSung", "BiauKai", "DFKai-SB"),
                    "tc-serif"),
    "PingFang HK": "hk",
    **dict.fromkeys(("Apple SD Gothic Neo", "AppleGothic", "Malgun Gothic", "Gulim", "Dotum"), "kr"),
    **dict.fromkeys(("AppleMyungjo", "Batang", "Gungsuh"), "kr-serif"),
    **dict.fromkeys(("Euphemia UCAS", "Euphemia"), "canadian"),
    **dict.fromkeys(("Plantagenet Cherokee",), "cherokee"),
    **dict.fromkeys(("Kefa",), "ethiopic"),
    **dict.fromkeys(("Mshtakan",), "armenian"),
    **dict.fromkeys(("Kokonor", "Microsoft Himalaya"), "tibetan"),
    **dict.fromkeys(("Mongolian Baiti", "Microsoft PhagsPa", "Microsoft Tai Le", "Microsoft New Tai Lue",
                     "Microsoft Yi Baiti", "Javanese Text", "Segoe UI Historic", "Sans Serif Collection",
                     "Arial Unicode MS"), "sans"),  # (Unicode's "code" is no monospace)
}  # fmt: skip
# Words in a family's name that tell its kind, first match wins (a device font LDS has no row for).
KIND_WORDS: tuple[tuple[str, str], ...] = (
    ("emoji", "emoji"), ("nastaliq", "urdu"), ("urdu", "urdu"),
    ("mono", "mono"), ("code", "mono"), ("console", "mono"), ("courier", "mono"), ("typewriter", "mono"),
    ("arabic", "arabic"), ("naskh", "arabic"), ("kufi", "arabic"), ("geeza", "arabic"), ("baghdad", "arabic"),
    ("damascus", "arabic"), ("beirut", "arabic"), ("farah", "arabic"), ("farisi", "arabic"), ("mishafi", "arabic"),
    ("nadeem", "arabic"), ("sana", "arabic"), ("waseem", "arabic"), ("al bayan", "arabic"), ("al nile", "arabic"),
    ("al tarikh", "arabic"), ("diwan", "arabic"), ("decotype", "arabic"), ("sakkal", "arabic"), ("andalus", "arabic"),
    ("hebrew", "hebrew"), ("raanana", "hebrew"), ("peninim", "hebrew"), ("david", "hebrew"), ("miriam", "hebrew"),
    ("narkisim", "hebrew"), ("frankruehl", "hebrew"), ("levenim", "hebrew"), ("aharoni", "hebrew"),
    ("gisha", "hebrew"), ("thonburi", "thai"), ("ayuthaya", "thai"), ("krungthep", "thai"), ("silom", "thai"),
    ("sathu", "thai"), ("sukhumvit", "thai"), ("angsana", "thai"), ("browallia", "thai"), ("cordia", "thai"),
    ("upc", "thai"), ("leelawadee", "thai"), ("thai", "thai"), ("devanagari", "devanagari"), ("mangal", "devanagari"),
    ("utsaah", "devanagari"), ("bangla", "bengali"), ("bengali", "bengali"), ("vrinda", "bengali"),
    ("tamil", "tamil"), ("latha", "tamil"), ("inaimathi", "tamil"), ("telugu", "telugu"), ("gautami", "telugu"),
    ("vani", "telugu"), ("kannada", "kannada"), ("tunga", "kannada"), ("malayalam", "malayalam"),
    ("kartika", "malayalam"), ("gujarati", "gujarati"), ("shruti", "gujarati"), ("gurmukhi", "gurmukhi"),
    ("raavi", "gurmukhi"), ("mukta mahee", "gurmukhi"), ("oriya", "oriya"), ("kalinga", "oriya"),
    ("sinhala", "sinhala"), ("iskoola", "sinhala"), ("lao", "lao"), ("khmer", "khmer"), ("myanmar", "myanmar"),
    ("armenian", "armenian"), ("georgian", "georgian"), ("ethiopic", "ethiopic"), ("muna", "sans"),
    ("mincho", "jp-serif"), ("gothic", "sans"), ("script", "script"), ("hand", "script"), ("brush", "script"),
    ("chancery", "script"), ("calligraph", "script"), ("corsiva", "script"), ("zapfino", "script"),
    ("snell", "script"), ("savoye", "script"), ("signpainter", "script"), ("noteworthy", "script"),
    ("marker felt", "script"), ("chalk", "script"), ("party let", "script"), ("luminari", "script"),
    ("trattatello", "script"), ("herculanum", "script"), ("papyrus", "script"), ("ink free", "script"),
    ("mv boli", "script"), ("segoe print", "script"), ("gabriola", "script"), ("mistral", "script"),
    ("vivaldi", "script"), ("symbol", "symbol"), ("dingbat", "dingbats"), ("ornament", "symbol"),
    # Android's fonts.xml names (sans-serif-light...) are Roboto's faces, not serif ones
    ("math", "math"), ("sans-serif", "sans"), ("serif", "serif"), ("roman", "serif"), ("times", "serif"),
    ("garamond", "oldstyle"), ("baskerville", "oldstyle"), ("caslon", "oldstyle"), ("bodoni", "serif"),
    ("didot", "serif"), ("song", "sc-serif"), ("ming", "tc-serif"), ("hei", "sc"),
)  # fmt: skip


def font_kind(family: str) -> str:
    """The kind of font a device family is (SIMILAR's keys): the table's, else the first word of its name that tells
    it, else sans."""
    if kind := FAMILY_KIND.get(family) or {font_key(k): v for k, v in FAMILY_KIND.items()}.get(font_key(family)):
        return kind
    name = family.casefold()
    return next((kind for word, kind in KIND_WORDS if word in name), "sans")


# The kinds that are a Latin design, not a script's, emoji or symbols. A missing family of one is drawn only by a
# stand-in its identity already uses (a metric-compatible family or nearest open design of another of its families),
# of its kind or a parent kind, never by another font this host has (a Windows identity on Linux would draw Consolas
# and Cascadia Code in the host's DejaVu Sans Mono, a font no Windows PC has, where Courier New's Liberation Mono is
# the identity's own monospace) nor by another family the identity has (two of its families would then draw alike,
# and a page that keeps one family per picture would miss the one listed later); without one it stays missing.
LATIN_KINDS = frozenset({"sans", "humanist", "geometric", "serif", "oldstyle", "mono", "script"})


def similar_substitutions(wanted: list[str], available: set[str]) -> dict[str, tuple[str, str]]:
    """For each wanted family this host does not have: (the installed family that stands in, how it was chosen:
    "metric" for a metric-compatible family, else the kind). Metric-compatible families first (30-metric-aliases.conf),
    then the family's nearest open design, then along its kind and the kind's parents a stand-in another of the
    `wanted` families takes (LATIN_KINDS); a script's family (emoji, CJK, Arabic...) takes the first installed open
    family of its script, else a Latin stand-in of the set."""
    installed = {font_key(f): f for f in sorted(available)}
    metric = {font_key(f): t for f, t in metric_substitutions(available).items()}

    def first(names: tuple[str, ...]) -> str | None:
        return next((installed[font_key(n)] for n in names if font_key(n) in installed), None)

    own: dict[str, list[str]] = {}  # kind -> the stand-ins of the identity's missing families of that kind
    core = {font_key(g[0]): i for i, g in enumerate(METRIC_FAMILIES)}  # a core family's first (Arial's)
    has = {font_key(f) for f in wanted} & set(installed)  # the identity's families this host has: no stand-ins
    for family in sorted(wanted, key=lambda f: core.get(font_key(f), len(core))):
        key = font_key(family)
        drawn = None if key in has else metric.get(key) or first(NEAREST.get(family, ()))
        if drawn and font_key(drawn) not in has:
            own.setdefault(font_kind(family), []).append(drawn)

    def chain(kind: str) -> list[str]:
        out: list[str] = []
        k: str | None = kind
        while k is not None:
            out.append(k)
            k = KIND_PARENT.get(k, None if k == "sans" else "sans")
        return out

    out: dict[str, tuple[str, str]] = {}
    for family in wanted:
        key = font_key(family)
        if key in installed:
            continue
        if key in metric:
            out[family] = (metric[key], "metric")
            continue
        kind = font_kind(family)
        if near := first(NEAREST.get(family, ())):
            out[family] = (near, kind)
            continue
        script = kind not in LATIN_KINDS  # its glyphs, not its design: an open family of its script draws them
        found = next(
            (
                f
                for k in chain(kind)
                if (
                    f := own[k][0]
                    if (k in LATIN_KINDS and own.get(k))
                    else first(SIMILAR[k])
                    if (k not in LATIN_KINDS and script)
                    else None
                )
            ),
            None,
        )
        if found:
            out[family] = (found, kind)
    return out


def desktop_missing(families: set[str]) -> list[str]:
    """The Linux desktop families not among `families` (fontconfig matches names case-insensitively)."""
    have = {f.casefold() for f in families}
    return [f for f in LINUX_DESKTOP if f.casefold() not in have]


def desktop_fonts_check(available: set[str]) -> tuple[str, str, str | None]:
    """(status, message, hint) for `lds doctor`: the fonts a profile here can show (system fonts and the library)."""
    if missing := desktop_missing(available):
        return (
            "warning",
            f"{len(available)} font families; the Linux desktop set lacks {', '.join(missing)}: profiles with this "
            "host's identity show fewer fonts than a Linux desktop",
            LINUX_DESKTOP_HINT,
        )
    return "ok", f"{len(available)} font families, the Linux desktop set among them", None


def keeps_host_identity(env: BrowserEnvironmentConfig) -> bool:
    """A profile that presents this host itself: no User-Agent, Client Hints, platform or mobile of another device.
    Only its font set takes this host's fontconfig rules (an alias such as Cousine -> Liberation Mono)."""
    return not any((env.user_agent, env.client_hints, env.platform, env.mobile))


async def host_identity_fonts(env: BrowserEnvironmentConfig, library: FontLibrary | None) -> FontSet | None:
    """The font set a Chromium profile without one shows when it keeps this host's identity (no User-Agent, Client
    Hints, platform or mobile of another device) on a Linux host whose system fonts lack part of the Linux desktop set:
    the host's families plus the missing ones the font library has, applied at launch by the profile's fontconfig
    (NATIVE). Only installed families. None: nothing to add, pages see the host's fonts as they are."""
    if library is None or not sys.platform.startswith("linux") or env.fonts or not keeps_host_identity(env):
        return None
    system = await installed_families()  # not cached: the set must list a system font installed since the start
    if not system or len(system) > 1900:  # no fontconfig (or more families than a set holds)
        return None
    have = {f.casefold() for f in await library.available_families("linux")}  # the library's Linux and neutral files
    add = {f for f in desktop_missing(system) if f.casefold() in have}
    if not add:
        return None
    try:
        return FontSet(families=sorted(system | add))
    except ValidationError:  # a host family name no set can hold (& < > " or a backslash): the host's fonts as they are
        return None


async def android_font_set(release: int, library: FontLibrary | None) -> FontSet | None:
    """Android `release`'s fonts.xml over this host's files (lds.runtime.browser.android_fonts): the names it gives
    pages; None when this host has none of its fonts."""
    cat = await asyncio.to_thread(android_fonts.catalog, release, library.dir if library else None)
    af = android_fonts.resolve(release, cat)
    return FontSet(families=af.families, aliases=af.aliases, android=release) if af.names else None


async def platform_fonts(env: BrowserEnvironmentConfig, library: FontLibrary | None) -> FontSet | None:
    """The font set an Android identity without one gets at launch on Linux, and on Windows and macOS with a build that
    has Linux's font stack (win-0033, mac-0033; the manager checks the build): its release's fonts.xml,
    the release from Client Hints' platformVersion (the newest LDS has without one)."""
    linux_fonts = sys.platform.startswith("linux") or sys.platform in ("win32", "darwin")
    if env.fonts or emulation.font_platform(env) != "android" or not linux_fonts:
        return None
    ch = env.client_hints
    release = android_fonts.release_for(ch.platform_version, ch.model) if ch else android_fonts.release_for(None)
    return await android_font_set(release, library)


# Windows 11's families as Chrome there finds them (no HoloLens MDL2 Assets, the Segoe UI Variable instances' names
# and not the variable font's own)
_WINDOWS_11 = [
    "Arial", "Arial Black", "Bahnschrift", "Calibri", "Cambria", "Cambria Math", "Candara", "Cascadia Code",
    "Cascadia Mono", "Comic Sans MS", "Consolas", "Constantia", "Corbel", "Courier New", "Ebrima",
    "Franklin Gothic Medium", "Gabriola", "Gadugi", "Georgia", "Impact", "Ink Free",
    "Javanese Text", "Leelawadee UI", "Lucida Console", "Lucida Sans Unicode", "Malgun Gothic", "Marlett",
    "Microsoft Himalaya", "Microsoft JhengHei", "Microsoft New Tai Lue", "Microsoft PhagsPa", "Microsoft Sans Serif",
    "Microsoft Tai Le", "Microsoft YaHei", "Microsoft Yi Baiti", "MingLiU-ExtB", "Mongolian Baiti", "MS Gothic",
    "MS PGothic", "MS UI Gothic", "MV Boli", "Myanmar Text", "Nirmala UI", "NSimSun", "Palatino Linotype",
    "Segoe Fluent Icons", "Segoe MDL2 Assets", "Segoe Print", "Segoe Script", "Segoe UI", "Segoe UI Emoji",
    "Segoe UI Historic", "Segoe UI Symbol", "Segoe UI Variable Display", "Segoe UI Variable Small",
    "Segoe UI Variable Text", "SimSun", "Sitka Text", "Sylfaen", "Symbol",
    "Tahoma", "Times New Roman", "Trebuchet MS", "Verdana", "Webdings", "Wingdings", "Yu Gothic",
    # in the core list (below) too: every Windows 10 and 11 install answers them
    "Franklin Gothic", "Microsoft JhengHei UI", "MingLiU_HKSCS-ExtB", "PMingLiU-ExtB", "SimSun-ExtB", "Sitka Small",
    # Windows 11 22H2's own (SansSerifCollection.ttf); a width probe on Windows 11 finds it
    "Sans Serif Collection",
]  # fmt: skip
# The other names Windows gives the files of a family (fontconfig over Windows' own fonts): their
# weights' legacy families ("Segoe UI Light") and the variable fonts' named instances ("Segoe UI Variable Display",
# "Sitka Banner"); Chrome there finds each. A closed set keeps only the names it lists, so off Windows (or for a Device
# Lab capture that never probed them) a page's measureText probe over about 311 families finds 53 of a Windows PC's
# 73 with the same font files, an inconsistent font set. A set keeps a name only where a face has it.
# The variable fonts' typographic families ("Segoe UI Variable", "Sitka") are fontconfig's, not DirectWrite's: Chrome
# on Windows 11 finds neither, only their instances' names.
WINDOWS_NAME_GROUPS = (
    ("Arial", "Arial Black"), ("Calibri", "Calibri Light"), ("Cambria", "Cambria Math"), ("Candara", "Candara Light"),
    ("Corbel", "Corbel Light"), ("Gulim", "GulimChe", "Dotum", "DotumChe"),
    ("Leelawadee UI", "Leelawadee UI Semilight"),
    ("MS Gothic", "MS PGothic", "MS UI Gothic"), ("Malgun Gothic", "Malgun Gothic Semilight"),
    ("Microsoft JhengHei", "Microsoft JhengHei Light", "Microsoft JhengHei UI", "Microsoft JhengHei UI Light"),
    ("Microsoft YaHei", "Microsoft YaHei Light", "Microsoft YaHei UI", "Microsoft YaHei UI Light"),
    ("MingLiU", "PMingLiU", "MingLiU_HKSCS"),
    ("MingLiU-ExtB", "MingLiU_HKSCS-ExtB", "MingLiU_MSCS-ExtB", "PMingLiU-ExtB"),
    ("Nirmala UI", "Nirmala UI Semilight", "Nirmala Text", "Nirmala Text Semilight"), ("SimSun", "NSimSun"),
    ("Segoe UI", "Segoe UI Black", "Segoe UI Light", "Segoe UI Semibold", "Segoe UI Semilight"),
    ("Segoe UI Variable Display", "Segoe UI Variable Small", "Segoe UI Variable Text"),
    ("Sitka Text", "Sitka Small", "Sitka Banner", "Sitka Display", "Sitka Heading", "Sitka Subheading"),
    ("Yu Gothic", "Yu Gothic Light", "Yu Gothic Medium", "Yu Gothic UI", "Yu Gothic UI Light", "Yu Gothic UI Semibold",
     "Yu Gothic UI Semilight"),
)  # fmt: skip


# The pairs in the capture page's 595-family probe for which patch 0104 could find a missing
# name by stripping a DirectWrite weight or stretch. File inventories do not probe CSS names.
WINDOWS_SUFFIX_CANDIDATES = (
    "Arial Black", "Arial Narrow", "Franklin Gothic Medium", "Calibri Light", "Candara Light", "Corbel Light",
    "Microsoft JhengHei Light", "Microsoft JhengHei UI Light", "Microsoft YaHei Light", "Microsoft YaHei UI Light",
    "Segoe UI Black", "Segoe UI Light", "Segoe UI Semibold", "Yu Gothic Light", "Yu Gothic Medium",
    "Yu Gothic UI Light", "Yu Gothic UI Semibold", "Avenir Next Condensed", "PT Sans Narrow", "DejaVu Sans Condensed",
    "DejaVu Serif Condensed", "Liberation Sans Narrow", "Ubuntu Condensed", "Nimbus Sans Narrow", "Roboto Condensed",
)  # fmt: skip


def windows_suffix_exclusions(families: Iterable[str]) -> list[str]:
    have = {f.casefold() for f in families}
    return [
        n for n in WINDOWS_SUFFIX_CANDIDATES if n.casefold() not in have and n.rpartition(" ")[0].casefold() in have
    ]


def windows_names(families: Iterable[str]) -> list[str]:
    """The names of WINDOWS_NAME_GROUPS that `families` lack and a family of theirs shares files with."""
    have = {font_key(f) for f in families}
    return [n for g in WINDOWS_NAME_GROUPS if have & {font_key(x) for x in g} for n in g if font_key(n) not in have]


def mac_unlisted(major: int | None) -> frozenset[str]:
    """The names a page can use on a Mac of this macOS version (None: the newest) that its font list lacks."""
    new = major is None or major >= 27
    listed = MAC_LISTED if new else MAC_LISTED | MAC_LISTED_UNTIL_26
    names = {*MAC_UNLISTED, *(MAC_UNLISTED_SINCE_27 if new else ())}
    return frozenset(names | (set(emulation.coretext_names()["unprobed"]) - listed))


def usable_names(os: str | None, version: str | None, listed: Iterable[str]) -> list[str]:
    """The families of a device whose capture has only the system's list (collectors before 1.20.0 made no probe
    beside Local Font Access): the listed ones and the names its OS answers besides."""
    have = set(listed)
    if os == "macos":
        major = (version or "").split(".")[0]
        extra = {*MAC_UNLISTED, *(MAC_UNLISTED_SINCE_27 if not major.isdigit() or int(major) >= 27 else ())}
    elif os == "windows":
        extra = {*WINDOWS_UNLISTED, *windows_names(have)}
    elif os == "linux":  # fontconfig's 30-metric-aliases.conf
        extra = {n for base, names in LINUX_METRIC_NAMES.items() if base in have for n in names}
    else:
        extra = set()
    return sorted(have | extra)


_MACOS = [
    "American Typewriter", "Andale Mono", "Apple Chancery", "Apple Color Emoji", "Apple SD Gothic Neo",
    "Apple Symbols", "AppleGothic", "AppleMyungjo", "Arial", "Arial Black", "Arial Hebrew", "Arial Narrow",
    "Arial Rounded MT Bold", "Arial Unicode MS", "Avenir", "Avenir Next", "Avenir Next Condensed", "Baskerville",
    "Big Caslon", "Bodoni 72", "Bradley Hand", "Brush Script MT", "Chalkboard", "Chalkboard SE", "Chalkduster",
    "Charter", "Cochin", "Comic Sans MS", "Copperplate", "Courier", "Courier New", "Didot", "DIN Alternate",
    "DIN Condensed", "Futura", "Geneva", "Georgia", "Gill Sans", "Helvetica", "Helvetica Neue", "Herculanum",
    "Hiragino Sans", "Hiragino Mincho ProN", "Hoefler Text", "Impact", "Lucida Grande", "Luminari", "Marker Felt",
    "Menlo", "Microsoft Sans Serif", "Monaco", "Noteworthy", "Optima", "Palatino", "Papyrus", "Phosphate",
    "PingFang SC", "PingFang TC", "Rockwell", "Savoye LET", "SignPainter", "Skia", "Snell Roundhand", "Tahoma",
    "Times", "Times New Roman", "Trattatello", "Trebuchet MS", "Verdana", "Webdings", "Wingdings", "Zapf Dingbats",
    "Zapfino",
    # the families every Mac has (CORE_FONTS_REQUIRED below) that the list above lacked: all are macOS's own
    "Al Nile", "Bangla Sangam MN", "Bodoni Ornaments", "Damascus", "Devanagari Sangam MN", "Euphemia UCAS", "Farah",
    "Geeza Pro", "Heiti SC", "Kefa", "Khmer Sangam MN", "Kohinoor Telugu", "Lao Sangam MN", "Noto Nastaliq Urdu",
    "Sinhala Sangam MN", "Symbol", "Tamil Sangam MN", "Thonburi",
]  # fmt: skip
# An OS's core font families, in the order a canvas font check draws them: each core family into a canvas, keeping one
# family per distinct picture, so a family that is missing, or drawn by the same font as an earlier one, is not found.
# Every Windows 10/11 install has every Windows core family, and every Mac every one of CORE_FONTS_REQUIRED["macos"];
# a font set without them reads as another OS's or as an altered one.
CORE_FONTS: dict[str, tuple[str, ...]] = {
    "windows": (
        "Arial", "Calibri", "Cambria Math", "Cambria", "Candara", "Comic Sans MS", "Consolas", "Constantia", "Corbel",
        "Courier New", "Ebrima", "Franklin Gothic", "Gabriola", "Georgia", "Impact", "Lucida Console",
        "Lucida Sans Unicode", "MS Gothic", "MS PGothic", "MV Boli", "Malgun Gothic", "Marlett", "Microsoft Himalaya",
        "Microsoft JhengHei", "Microsoft New Tai Lue", "Microsoft PhagsPa", "Microsoft Sans Serif", "Microsoft YaHei",
        "Microsoft Yi Baiti", "MingLiU-ExtB", "Mongolian Baiti", "PMingLiU-ExtB", "Palatino Linotype", "Segoe Print",
        "Segoe Script", "Segoe UI Symbol", "Segoe UI", "SimSun", "SimSun-ExtB", "Sylfaen", "Trebuchet MS", "Verdana",
        "Webdings", "Gadugi", "Javanese Text", "Microsoft JhengHei UI", "Myanmar Text", "Sitka Small", "Yu Gothic",
        "MS UI Gothic", "Microsoft Tai Le", "MingLiU_HKSCS-ExtB", "Symbol", "Segoe UI Emoji", "Bahnschrift",
    ),
    "macos": (
        "Al Bayan", "Al Nile", "Al Tarikh", "American Typewriter", "Andale Mono", "Apple Braille", "Apple Chancery",
        "Apple Color Emoji", "Apple SD Gothic Neo", "Apple Symbols", "AppleGothic", "AppleMyungjo", "Arial Black",
        "Arial Hebrew", "Arial Narrow", "Arial Rounded MT Bold", "Arial Unicode MS", "Arial", "Avenir Next Condensed",
        "Avenir Next", "Avenir", "Ayuthaya", "Baghdad", "Bangla MN", "Bangla Sangam MN", "Baskerville", "Beirut",
        "Big Caslon", "Bodoni Ornaments", "Bradley Hand", "Brush Script MT", "Chalkboard SE", "Chalkboard",
        "Chalkduster", "Cochin", "Comic Sans MS", "Copperplate", "Corsiva Hebrew", "Courier New", "Damascus",
        "DecoType Naskh", "Devanagari MT", "Devanagari Sangam MN", "Didot", "Diwan Kufi", "Diwan Thuluth",
        "Euphemia UCAS", "Farah", "Farisi", "Futura", "GB18030 Bitmap", "Geeza Pro", "Geneva", "Georgia", "Gill Sans",
        "Gujarati MT", "Gujarati Sangam MN", "Gurmukhi MN", "Gurmukhi MT", "Gurmukhi Sangam MN", "Heiti SC",
        "Helvetica Neue", "Helvetica", "Herculanum", "Hiragino Sans GB", "Hiragino Sans", "Hoefler Text",
        "ITF Devanagari", "Impact", "InaiMathi", "Kannada MN", "Kefa", "Khmer MN", "Khmer Sangam MN", "Kohinoor Bangla",
        "Kohinoor Telugu", "Kokonor", "Krungthep", "KufiStandardGK", "Lao MN", "Lao Sangam MN", "Lucida Grande",
        "Luminari", "Marker Felt", "Menlo", "Microsoft Sans Serif", "Mishafi Gold", "Monaco", "Mshtakan", "Muna",
        "Nadeem", "New Peninim MT", "Noteworthy", "Optima", "Oriya Sangam MN", "PT Mono", "PT Sans Caption",
        "PT Sans Narrow", "PT Sans", "PT Serif Caption", "PT Serif", "Palatino", "Papyrus", "Phosphate", "PingFang HK",
        "Plantagenet Cherokee", "Raanana", "STIXGeneral", "STIXIntegralsD", "STIXIntegralsSm", "STIXIntegralsUp",
        "STIXIntegralsUpD", "STIXIntegralsUpSm", "STIXSizeFiveSym", "STIXSizeFourSym", "STIXSizeOneSym",
        "STIXSizeThreeSym", "STIXSizeTwoSym", "STIXVariants", "STSong", "Sana", "Sathu", "Savoye LET", "SignPainter",
        "Silom", "Sinhala Sangam MN", "Skia", "Snell Roundhand", "Songti SC", "Sukhumvit Set", "Symbol", "Tahoma",
        "Tamil Sangam MN", "Telugu Sangam MN", "Thonburi", "Trattatello", "Trebuchet MS", "Verdana", "Waseem",
        "Zapfino", "Charter", "DIN Alternate", "DIN Condensed", "Noto Nastaliq Urdu", "Rockwell", "Zapf Dingbats",
        "Courier", "BlinkMacSystemFont", "Mishafi", "Myanmar MN", "Myanmar Sangam MN", "Oriya MN", "Songti TC",
        "Tamil MN", "Telugu MN", "Webdings", "Wingdings",
    ),
}  # fmt: skip
CORE_FONTS_REQUIRED: dict[str, frozenset[str]] = {
    "windows": frozenset(CORE_FONTS["windows"]),
    "macos": frozenset((
        "Al Nile", "American Typewriter", "Apple Color Emoji", "Apple SD Gothic Neo", "Apple Symbols", "AppleGothic",
        "Arial Hebrew", "Arial Rounded MT Bold", "Arial", "Avenir Next Condensed", "Avenir Next", "Avenir",
        "Bangla Sangam MN", "Baskerville", "Bodoni Ornaments", "Bradley Hand", "Chalkboard SE", "Chalkduster", "Cochin",
        "Copperplate", "Courier New", "Damascus", "Devanagari Sangam MN", "Didot", "Euphemia UCAS", "Farah", "Futura",
        "Geeza Pro", "Georgia", "Gill Sans", "Heiti SC", "Helvetica Neue", "Helvetica", "Hiragino Sans",
        "Hoefler Text", "Kefa", "Khmer Sangam MN", "Kohinoor Telugu", "Lao Sangam MN", "Marker Felt", "Menlo",
        "Noteworthy", "Optima", "Palatino", "Papyrus", "Savoye LET", "SignPainter", "Sinhala Sangam MN",
        "Snell Roundhand", "Symbol", "Tamil Sangam MN", "Thonburi", "Trebuchet MS", "Zapfino", "Charter",
        "DIN Alternate", "DIN Condensed", "Noto Nastaliq Urdu", "Rockwell",
    )),
}  # fmt: skip
CORE_FONTS_EFFECT = {
    # with the PC's files in the font library a Windows identity's set is complete on Linux too
    "windows": "pages that check a Windows PC's core fonts find a set no Windows install has (an inconsistent font "
    "fingerprint)",
    "macos": "pages that check a Mac's core fonts find a set no Mac has (fonts masked or altered)",
}
OS_LABEL = {"windows": "Windows PC", "macos": "Mac"}
HOST_LABEL = {"windows": "Windows", "macos": "macOS"}


def core_fonts_issue(os_name: str, gap: list[str], where: str) -> tuple[str, str]:
    """(message, hint) of the core_fonts warning: `gap` (core_font_gap) of an `os_name` identity whose
    fonts come from `where` (this host, its font library)."""
    total, label = len(CORE_FONTS_REQUIRED[os_name]), OS_LABEL[os_name]
    shown = ", ".join(gap[:6]) + (f" and {len(gap) - 6} more" if len(gap) > 6 else "")
    return (
        f"{len(gap)} of the {total} core font families every {label} has are not in the "
        f"profile's fonts from {where}, or draw like another family ({shown}): {CORE_FONTS_EFFECT[os_name]}; the CPU "
        "architecture plays no part in it",
        f"`lds fonts import-system` on a licensed {label} brings its families into the font library (LDS ships no "
        f"Windows or Apple fonts), or run the profile on a {HOST_LABEL[os_name]} host",
    )


def core_font_gap(os_name: str, families: Iterable[str], available: Iterable[str]) -> list[str]:
    """The core families of `os_name` that a canvas font check cannot find in a set of `families`
    on a host with the `available` fonts: not in the set, or drawn (by itself or its substitute, similar_substitutions)
    by the same font as a family before it in the core list. Empty: the check passes, or LDS has no list for the OS."""
    core, need = CORE_FONTS.get(os_name, ()), CORE_FONTS_REQUIRED.get(os_name, frozenset())
    named = {font_key(f) for f in families}
    installed = {font_key(f) for f in available}
    subs = similar_substitutions([f for f in core if font_key(f) in named], set(available))
    seen: set[str] = set()
    gap = []
    for family in core:
        key = font_key(family)
        drawn = (key if key in installed else font_key(subs[family][0]) if family in subs else None) if key in named \
            else None  # fmt: skip
        if family in need and (drawn is None or drawn in seen):
            gap.append(family)
        if drawn is not None:
            seen.add(drawn)
    return gap


_LINUX = [
    "DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif", "Liberation Mono", "Liberation Sans", "Liberation Sans Narrow",
    "Liberation Serif", "Noto Color Emoji", "Noto Mono", "Noto Sans", "Noto Sans Mono", "Noto Serif",
    "Noto Sans CJK JP", "Noto Sans CJK KR", "Noto Sans CJK SC", "Noto Sans CJK TC", "Noto Serif CJK JP",
    "Ubuntu", "Ubuntu Mono", "Ubuntu Sans", "Ubuntu Sans Mono", "FreeMono", "FreeSans", "FreeSerif",
]  # fmt: skip

# Android's is no list: its release's fonts.xml (android_font_set), computed for this host by the API
PRESETS: list[dict[str, Any]] = [
    {"id": "windows-11", "name": "Windows 11", "families": _WINDOWS_11, "aliases": {}},
    {"id": "macos", "name": "macOS", "families": _MACOS, "aliases": {}},
    {"id": "linux", "name": "Linux (Ubuntu desktop)", "families": _LINUX, "aliases": {}},
]
HOST_OS = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
# the preset a profile of another OS's identity shows without a font set: its OS's (an iPhone's and iPad's: macOS's)
IDENTITY_PRESET = {"windows": "windows-11", "macos": "macos", "ios": "macos", "linux": "linux", "chromeos": "linux"}


def identity_fonts(env: BrowserEnvironmentConfig) -> FontSet | None:
    """The font set a Chromium profile of another OS's identity shows without one (an Android one gets its fonts.xml,
    platform_fonts): that OS's preset in a closed fontconfig, a family this host lacks drawn by its nearest installed
    one under the device's name (auto_substitute, as a new profile's set), so no family of this host reaches pages
    under its own name. None for this host's own OS, whose fonts are the identity's (host_identity_fonts)."""
    preset = IDENTITY_PRESET.get(chrome_ranges.target_os(env) or "")
    if env.fonts or preset is None or preset == IDENTITY_PRESET[HOST_OS]:
        return None
    return FontSet(families=next(p["families"] for p in PRESETS if p["id"] == preset), auto_substitute=True)
