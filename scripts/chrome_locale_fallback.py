"""Writes backend/lds/services/chrome_locale_fallback.json: the ICU4X locale fallback data Chromium's
base::i18n::LanguageTagMatcher walks (l10n_util::CheckAndResolveLocale; lds.services.exit_locale.chrome_locale), read
from a Chromium tree's vendored icu_locale_fallback_data (CLDR's parent locales and the likely scripts of languages and
of language-region pairs), the build's UI locales (ui/base/l10n/l10n_util_locales_list.inc) and each one's default
preferred languages (IDS_ACCEPT_LANGUAGES, components/strings: intl.accept_languages, navigator.languages and
Accept-Language of a new profile; a locale without a translation takes the English "en-US,en"), and Chrome's generic
font defaults on macOS and Windows per UI locale (chrome/app/resources/locale_settings_{mac,win}.grd and their
platform_locale_settings translations: font_defaults, emulation.generic_fonts). Rerun after a Chromium update:

    python -I scripts/chrome_locale_fallback.py CHROMIUM_SRC OUT_DIR   (OUT_DIR: the build's, e.g. out/lds)"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

DATA = "third_party/rust/chromium_crates_io/vendor/icu_locale_fallback_data-v2/data"
OUT = Path(__file__).resolve().parents[1] / "backend/lds/services/chrome_locale_fallback.json"
ESC = {"0": 0, "n": 10, "r": 13, "t": 9, "\\": 92, '"': 34, "'": 39}
# IDS_<GENERIC>_FONT_FAMILY[_<SCRIPT>] -> Chrome's pref webkit.webprefs.fonts.<generic>.<script> (pref_names.h)
FONT_MESSAGE = re.compile(r"IDS_(STANDARD|FIXED|SERIF|SANS_SERIF|CURSIVE|FANTASY|MATH)_FONT_FAMILY(?:_(\w+))?")
FONT_SCRIPTS = {
    None: "Zyyy", "JAPANESE": "Jpan", "KOREAN": "Hang", "SIMPLIFIED_HAN": "Hans", "TRADITIONAL_HAN": "Hant",
    "DEVANAGARI": "Deva", "ARABIC_NASTALIQ": "Aran", "CYRILLIC": "Cyrl", "GREEK": "Grek", "ARABIC": "Arab",
}  # fmt: skip


def blobs(path: Path) -> list[bytes]:
    """The databake file's byte-string literals (Rust escapes decoded), in order."""
    out = []
    for lit in re.findall(rb'from_bytes_unchecked\(b"((?:[^"\\]|\\.)*)"\)', path.read_bytes()):
        b, i = bytearray(), 0
        while i < len(lit):
            if lit[i] != 92:
                b.append(lit[i])
                i += 1
            elif lit[i + 1 : i + 2] == b"x":
                b.append(int(lit[i + 2 : i + 4], 16))
                i += 4
            else:
                b.append(ESC[chr(lit[i + 1])])
                i += 2
        out.append(bytes(b))
    return out


def strs(blob: bytes, size: int) -> list[str]:
    return [blob[i : i + size].rstrip(b"\0").decode() for i in range(0, len(blob), size)]


def var_strs(blob: bytes) -> list[str]:
    """A VarZeroVec16 of strings: its count, the start of each element after the first, the elements."""
    n = int.from_bytes(blob[:2], "little")
    starts = [0] + [int.from_bytes(blob[2 + 2 * k : 4 + 2 * k], "little") for k in range(n - 1)]
    data = blob[2 * n :]
    return [data[a:b].decode() for a, b in zip(starts, [*starts[1:], len(data)], strict=True)]


def parents(blob_keys: bytes, blob_values: bytes) -> dict[str, str]:
    out = {}
    for key, i in zip(var_strs(blob_keys), range(0, len(blob_values), 12), strict=True):
        v = blob_values[i : i + 12]  # (Language, Option<Script>, Option<Region>)
        parts = [v[:3].rstrip(b"\0").decode()]
        parts += [v[4:8].decode()] if v[3] else []
        parts += [v[9:12].rstrip(b"\0").decode()] if v[8] else []
        out[key] = "-".join(parts)
    return out


def font_pref(message: str) -> str | None:
    m = FONT_MESSAGE.fullmatch(message)
    if not m or m[2] not in FONT_SCRIPTS:  # IDS_FIXED_FONT_FAMILY_ALT_WIN, IDS_NTP_FONT_FAMILY
        return None
    return f"{m[1].lower().replace('_', '')}.{FONT_SCRIPTS[m[2]]}"


def font_defaults(src: Path, platform: str) -> dict[str, dict[str, str]]:
    """Chrome's font pref defaults on `platform` ("mac", "win"): "" the English ones, each UI locale its translations
    that differ (a value starting with "," is a list, the first family installed wins: Blink's
    GenericFontFamilySettings resolves it). Windows' fixed default is Consolas where it names Courier: a stock Windows
    smooths text with ClearType (prefs_tab_helper.cc ShouldUseAlternateDefaultFixedFont)."""
    grd = src / f"chrome/app/resources/locale_settings_{platform}.grd"
    text = grd.read_text(encoding="utf-8")
    found = re.findall(r'<message name="(IDS_\w+)"[^>]*>(.*?)</message>', text, re.S)
    messages = {n: " ".join(v.split()) for n, v in found}

    def prefs(found: dict[str, str]) -> dict[str, str]:
        out = {k: v for n, v in found.items() if (k := font_pref(n))}
        if platform == "win" and out.get("fixed.Zyyy", "").lower().startswith("courier"):
            out["fixed.Zyyy"] = messages["IDS_FIXED_FONT_FAMILY_ALT_WIN"]
        return out

    table = {"": prefs(messages)}
    for path, lang in re.findall(r'<file path="([^"]+\.xtb)" lang="([^"]+)"', text):
        xtb = (grd.parent / path).read_text(encoding="utf-8")
        found = dict(re.findall(r'<translation id="(IDS_\w+)">([^<]*)</translation>', xtb))
        if diff := {k: v for k, v in prefs({**messages, **found}).items() if v != table[""].get(k)}:
            table[lang] = diff
    return table


def main(src: str, out_dir: str) -> None:
    data = Path(src) / DATA
    pk, pv = blobs(data / "locale_parents_v1.rs.data")
    _ls_k, _ls_v, lr_k, lr_v, l_k, l_v = blobs(data / "locale_likely_subtags_language_v1.rs.data")
    inc = (Path(src) / out_dir / "gen/ui/base/l10n/l10n_util_locales_list.inc").read_text()
    locales = re.findall(r"PLATFORM_LOCALE\(([\w-]+)\)", inc)
    strings = Path(src) / "components/strings"

    def accept(locale: str) -> list[str]:
        f = strings / f"components_locale_settings_{locale}.xtb"
        m = re.search(r'id="IDS_ACCEPT_LANGUAGES">([^<]+)<', f.read_text(encoding="utf-8")) if f.is_file() else None
        return (m[1] if m else "en-US,en").split(",")

    doc = {
        "accept_languages": {loc: accept(loc) for loc in locales},
        "locales": locales,
        "parents": parents(pk, pv),
        "language_script": dict(zip(strs(l_k, 3), [s[:4] for s in strs(l_v, 7)], strict=True)),
        "language_region_script": {
            f"{k[:3].rstrip(chr(0))}-{k[3:].rstrip(chr(0))}": s
            for k, s in zip([lr_k[i : i + 6].decode() for i in range(0, len(lr_k), 6)], strs(lr_v, 4), strict=True)
        },
        "font_defaults": {p: font_defaults(Path(src), p) for p in ("mac", "win")},
    }
    OUT.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(len(doc["locales"]), "locales,", len(doc["parents"]), "parents,", len(doc["language_script"]), "languages")


if __name__ == "__main__":
    main(*sys.argv[1:3])
