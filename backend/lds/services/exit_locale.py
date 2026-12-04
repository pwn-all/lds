"""Everything a page can tie to a place follows the exit of the profile's route: its time
zone, its position, its languages (navigator.languages, Accept-Language) and its Intl locale are those of the country
the route's last check located — the proxy's exit, else this machine's own IP — as for a person browsing from there.

The country's language is CLDR's likely language of the region (country_languages.json, written by
scripts/country_languages.mjs from ICU), English where the web is used mostly in English although CLDR names another
language (ENGLISH_WEB). The lists are each browser's own default form for that language, Chrome's with its UI language
first (as a user puts it there), so that navigator.language is its Intl locale."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

# CLDR's likely language there is not the one browsers there mostly run in (StatCounter's language shares of these
# countries are English): India, Pakistan, the Philippines, Kenya, Uganda, Ghana, Zimbabwe, Namibia, Papua New Guinea,
# Sri Lanka. shortcut: a fixed list, revisit when CLDR or the shares move
ENGLISH_WEB = frozenset({"IN", "PK", "PH", "KE", "UG", "GH", "ZW", "NA", "PG", "LK"})
EXIT_ACCURACY = 50.0  # m: the geolocation accuracy reported for an exit's (city-level GeoIP) position


@cache
def _regions_doc() -> dict[str, Any]:
    return dict(json.loads(Path(__file__).with_name("country_languages.json").read_text(encoding="utf-8")))


@cache
def _regions() -> dict[str, str]:
    return dict(_regions_doc()["regions"])


def locale_of(country: str | None) -> str | None:
    """The BCP 47 locale of a country (ISO 3166-1 alpha-2): its language and the country, None for an unknown code."""
    if not country or len(country) != 2:
        return None
    cc = country.upper()
    return f"en-{cc}" if cc in ENGLISH_WEB else _regions().get(cc)


# the OSes whose Chrome starts with its UI locale's IDS_ACCEPT_LANGUAGES (language_prefs.cc): every desktop one, and a
# profile that presents none (None: this host's own, a desktop); Android's is untested, iOS' Chrome is WebKit
NOT_CHROME_DESKTOP = frozenset({"android", "ios"})


def languages_of(country: str | None, engine: str = "chromium", os_name: str | None = None) -> list[str] | None:
    """The preferred languages a browser set up in that country has: desktop Chrome's (`os_name`, None: this host's)
    where it has a UI in the country's language, that UI locale's own default list (IDS_ACCEPT_LANGUAGES: Chrome in
    Japanese starts with ja, en-US, en, in Spanish es-ES, es, in Mexico's es-419, es; Chrome 158 on macOS in 13
    languages); else the locale, its base language, then en-US and en, as Chrome adds English; either with the UI
    locale moved to the top (de, de-DE, en-US, en; en-US, sq-AL, sq, en); or Safari's (the locale
    alone; its Accept-Language adds the base language, engines.safari_accept_language)."""
    tag = locale_of(country)
    if tag is None:
        return None
    if engine == "webkit":
        return [tag]
    ui = chrome_locale(tag, os_name)
    if os_name not in NOT_CHROME_DESKTOP and _subtags(ui)[0] == _subtags(tag)[0]:
        out = list(_fallback_data()["accept_languages"][ui])
    else:
        base = tag.split("-")[0]
        out = list(dict.fromkeys((tag, "en-US", "en") if base == "en" else (tag, base, "en-US", "en")))  # UK: en-GB
    # a worker's navigator.language is Intl's locale, Chrome's UI locale (de-DE beside de, as Chrome in German
    # starts): the UI language first, as chrome://settings/languages' "Move to the top" puts it;
    # a language Chrome has no UI in (sq-AL) stays second, after the UI's English
    return [ui, *(t for t in out if t != ui)]


# Chrome's Intl default locale is its UI locale (captures: ru-RU languages give "ru" on a Mac, cs-CZ "cs" on Android),
# which l10n_util::CheckAndResolveLocale picks among the build's locales/*.pak with base::i18n::LanguageTagMatcher over
# ICU4X's fallback data: chrome_locale_fallback.json (scripts/chrome_locale_fallback.py, from the Chromium tree).
# shortcut: Chrome on Android ships more (az, hy, ka, ...): an Android identity in such a country gets en-US here
EDGE_WEIGHTS = {  # language_tag_matcher.cc GetEdgeWeight; every other edge weighs 1
    ("es-419", "es-MX"): 0.8, ("en-001", "en-GB"): 0.8, ("en-001", "en-US"): 0.9, ("en", "en-US"): 0.8,
    ("en", "en-GB"): 0.9, ("es", "es-419"): 0.8, ("pt", "pt-BR"): 0.8, ("zh", "zh-CN"): 0.8, ("zh-Hant", "zh-TW"): 0.8,
}  # fmt: skip
# LanguageTagPreferenceGraph's own edges: Philippine and Liberian English to en-US, Canadian English to en-GB
EXTRA_EDGES = (("en-PH", "en-US"), ("en-LR", "en-US"), ("en-CA", "en-GB"), ("en", "en-GB"))
ALIASES = {"iw": "he", "tl": "fil"}  # the legacy codes ICU4X's canonicalizer replaces with a UI locale's
# Chrome on macOS takes the .lproj Cocoa prefers for the system language first (l10n_util_mac.mm
# OverrideLocaleWithCocoaLocale; en.lproj as en-US): the exit countries' locales where NSBundle on macOS 27.2 picks
# another than the matcher would (preferredLocalizationsFromArray:forPreferences: over LDS Chromium.app).
# shortcut: only the exit countries' locales, rerun that call over a new tag a Mac identity is given
MAC_LOCALES = {"en-CA": "en-US", "en-FM": "en-US", "en-GS": "en-US", "en-SX": "en-US", "en-LK": "en-GB", "ms-CC": "ms",
               "sr-ME": "sr"}  # fmt: skip


@cache
def _fallback_data() -> dict[str, Any]:
    return dict(json.loads(Path(__file__).with_name("chrome_locale_fallback.json").read_text(encoding="utf-8")))


def _subtags(tag: str) -> tuple[str, str | None, str | None]:
    parts = tag.replace("_", "-").split("-")
    lang = ALIASES.get(parts[0].lower(), parts[0].lower())
    script = next((p.title() for p in parts[1:2] if len(p) == 4 and p.isalpha()), None)
    region = next((p.upper() for p in parts[1 + bool(script) :][:1] if len(p) == 2 or (len(p) == 3 and p.isdigit())),
                  None)  # fmt: skip
    return lang, script, region


def _join(lang: str, script: str | None, region: str | None) -> str:
    return "-".join(p for p in (lang, script, region) if p)


def _fallbacks(tag: str) -> list[str]:
    """ICU4X's language-priority fallback chain of a tag without the tag itself and und (language_tag_matcher.cc
    GetFallbackLocales): CLDR's parent locale, else the region dropped, keeping a script the region implies (sr-ME:
    sr-Latn), then und."""
    data = _fallback_data()
    lang, script, region = _subtags(tag)
    default = None
    if script or region:  # ICU4X normalize(): a script the language and region imply is dropped
        default = data["language_region_script"].get(f"{lang}-{region}") or data["language_script"].get(lang)
    max_script, script = script or default, None if script == default else script
    chain, cur = [], (lang, script, region)
    while cur != ("und", None, None):
        chain.append(_join(*cur))
        if parent := data["parents"].get(chain[-1]):
            cur = _subtags(parent)
        elif cur[2]:
            cur = (cur[0], max_script if data["language_script"].get(cur[0]) != max_script else None, None)
        else:
            cur = ("und", None, None)
    return chain[1:] if chain and chain[0] == _join(*_subtags(tag)) else chain


@cache
def _closest_locales() -> dict[str, str]:
    """LanguageTagMatcher's graph: each UI locale and each tag on a locale's fallback chain with the UI locale it
    reaches at the least edge weight (an edge from a fallback to the more specific tag)."""
    locales = _fallback_data()["locales"]
    edges: dict[str, list[str]] = {}
    for loc in locales:
        for child, parent in zip([loc, *_fallbacks(loc)], _fallbacks(loc), strict=False):
            edges.setdefault(parent, []).append(child)
    for parent, child in EXTRA_EDGES:
        edges.setdefault(parent, []).append(child)
    best: dict[str, tuple[float, str]] = {loc: (0.0, loc) for loc in locales}

    def dfs(node: str) -> tuple[float, str]:
        if node not in best:
            found = (float("inf"), node)
            for child in edges.get(node, ()):
                d, loc = dfs(child)
                if d + EDGE_WEIGHTS.get((node, child), 1.0) < found[0]:  # the first child wins a tie, as in Chrome
                    found = (d + EDGE_WEIGHTS.get((node, child), 1.0), loc)
            if found[0] == float("inf"):
                return found
            best[node] = found
        return best[node]

    for node in list(edges):
        dfs(node)
    return {node: loc for node, (_d, loc) in best.items()}


def chrome_locale(tag: str, os_name: str | None = None) -> str:
    """Chrome's UI locale for a language tag on the OS a profile presents (chrome_ranges.target_os): on macOS Cocoa's
    pick where it differs (MAC_LOCALES); else l10n_util::CheckAndResolveLocale (LanguageTagMatcher::Match): the tag's
    own node of the matcher's graph, else the first node on its fallback chain (en-KE: en-001, so en-GB; es-GQ: es;
    sr-ME: sr-Latn, none); else en-US, Chrome's last resort."""
    if os_name == "macos" and tag in MAC_LOCALES:
        return MAC_LOCALES[tag]
    closest = _closest_locales()
    return next((closest[t] for t in (_join(*_subtags(tag)), *_fallbacks(tag)) if t in closest), "en-US")


def font_defaults() -> dict[str, dict[str, dict[str, str]]]:
    """Chrome's generic font defaults per OS ("mac", "win") and UI locale ("": the English ones; a locale: its
    translations that differ), keyed by Chrome's pref names "<generic>.<script>" (chrome_locale_fallback.json)."""
    return dict(_fallback_data()["font_defaults"])


# Chrome registers no default font for its UI locale's own script (prefs_tab_helper.cc GetScriptOfBrowserLocale: that
# script's text keeps the Common script's families); its Han, Korean and Japanese locales by hand, else ICU's likely one
UI_SCRIPTS = {"zh-CN": "Hans", "zh-TW": "Hant", "ko": "Hang", "ja": "Jpan"}


def ui_script(locale: str) -> str | None:
    """The script of a Chrome UI locale as Chrome's font prefs name it (ru: Cyrl, ko: Hang, en-GB: Latn)."""
    if locale in UI_SCRIPTS:
        return UI_SCRIPTS[locale]
    lang, script, region = _subtags(locale)
    data = _fallback_data()
    return script or data["language_region_script"].get(f"{lang}-{region}") or data["language_script"].get(lang)


# Apple's novelty voices (Albert, Bad News, ...) and its Eloquence voices (Eddy, Flo, ...): never a system's default
NOT_DEFAULT_VOICES = ("com.apple.speech.synthesis.voice.", "com.apple.eloquence.")


def voice_first(voices: list[Any] | None, name: str) -> list[Any] | None:
    """The voices with the one named `name` first (the default: Chrome makes the first one it, Safari lists the
    system voice first); unchanged without it."""
    i = next((k for k, v in enumerate(voices or []) if isinstance(v, dict) and v.get("name") == name), None)
    return voices if not i or voices is None else [voices[i], *voices[:i], *voices[i + 1 :]]


def default_voice_first(voices: list[Any] | None, language: str) -> list[Any] | None:
    """The device's voices with the exit language's first (the system voice follows the language a
    browser set up there has): the first regular local voice of that language, else of its base language; the device's
    own order where it has no local voice of the language. A network voice (Google's, local False) is never the system
    voice: Chrome lists them after the OS's, and pages compare the default local voice with the language."""
    base = language.split("-")[0].lower()

    def rank(v: dict[str, Any]) -> tuple[bool, bool, bool]:
        lang = str(v.get("lang") or "").replace("_", "-").lower()
        novelty = str(v.get("uri") or "").startswith(NOT_DEFAULT_VOICES)
        return lang != language.lower(), lang.split("-")[0] != base, novelty

    own = [
        (rank(v), k)
        for k, v in enumerate(voices or [])
        if isinstance(v, dict) and v.get("name") and v.get("local") is not False
    ]
    if not own or min(own)[0][1]:  # no voice of the language
        return voices
    return voice_first(voices, voices[min(own)[1]]["name"])  # type: ignore[index]


def mac_voices_in(voices: list[Any] | None, language: str) -> list[Any] | None:
    """A Mac's captured voices as a Mac set up in `language` lists them (the exit's language: a Mac names its cameras
    in it too, apple_names): where the device's own voices are one macOS system language's whole list (voice_classes,
    made on one macOS: the same voices, named and sorted in each language), the list of `language`, then the network
    voices (Google's) as captured; anything else unchanged (not a Russian MacBook's "Eddy (немецкий (Германия))"
    beside the German exit's "MacBook Air-Kamera")."""
    from lds.runtime.browser import emulation  # here: emulation imports this module

    own = [v.get("name") for v in voices or [] if isinstance(v, dict) and v.get("local") is not False]
    lists = emulation.voice_classes()["macos"]["lists"].values()
    if not own or not any(own == [x["name"] for x in lst] for lst in lists):
        return voices
    return [*({"name": t.name, "lang": t.lang, "local": True} for t in emulation.mac_voices(language, google=False)),
            *(v for v in voices or [] if isinstance(v, dict) and v.get("local") is False)]  # fmt: skip


def windows_voices_in(voices: list[Any] | None, language: str) -> list[Any] | None:
    """A Windows PC's captured voices as one set up in `language` lists them, as mac_voices_in a Mac's: where the
    device's own voices are exactly one speech pack (voice_classes: the pack its display language installs, an English
    Windows' David, Mark and Zira), the pack of `language` (emulation.windows_voices, what the class gives), then the
    network voices (Google's) as captured; anything else unchanged. Otherwise an English Windows on a German exit
    keeps David as the default beside the German Intl locale, and a page's speech test sees the default local voice's
    language is not the locale's."""
    from lds.runtime.browser import emulation  # here: emulation imports this module

    own = [v.get("name") for v in voices or [] if isinstance(v, dict) and v.get("local") is not False]
    if not own or own not in emulation.voice_classes()["windows"]["packs"].values():
        return voices
    pack = [v for v in emulation.windows_voices(language) if v not in emulation.GOOGLE_VOICES]
    return [*({"name": t.name, "lang": t.lang, "local": True} for t in pack),
            *(v for v in voices or [] if isinstance(v, dict) and v.get("local") is False)]  # fmt: skip


def android_voices_in(voices: list[Any] | None, language: str) -> list[Any] | None:
    """An Android phone's captured voice as one set up in `language` has it: Chrome on Android lists one voice, its TTS
    default (the system language), named by Android's ICU in that language ("English United States", en_US: two
    captures). Where the device's list is that one voice, the one of `language` ("Deutsch Deutschland",
    de_DE; country_languages.json's android_voices); anything else unchanged. Otherwise a German exit keeps
    "English United States" and the default voice's language is not the locale's.
    shortcut: assumes Google's TTS speaks every exit language, revisit with a capture of an Android in one it lacks"""
    name = _regions_doc()["android_voices"].get(language)
    one = voices[0] if voices and len(voices) == 1 and isinstance(voices[0], dict) else None
    if not name or not one or one.get("local") is False or "_" not in str(one.get("lang") or ""):
        return voices
    return [{**one, "name": name, "lang": language.replace("-", "_")}]


def system_voices(voices: list[Any] | None, locale: str, languages: list[str] | None, os_name: str | None) -> Any:
    """A device's voices on its own system set up in `locale` (a profile's own language, not its exit's): a Mac's,
    Windows PC's or Android phone's list renamed as there (mac_voices_in, windows_voices_in, android_voices_in) and
    that language's voice first, by the system's tag (the first language where it is the locale's: es-MX's Paulina,
    else the locale's own)."""
    first = (languages or [""])[0]
    tag = first if first.split("-")[0].lower() == locale.split("-")[0].lower() else locale
    own = {"macos": mac_voices_in, "windows": windows_voices_in, "android": android_voices_in}.get(os_name or "")
    return default_voice_first(own(voices, tag) if own else voices, tag)


def exit_values(
    place: dict[str, Any] | None, engine: str = "chromium", voices: list[Any] | None = None, os_name: str | None = None
) -> dict[str, Any]:
    """The environment values a located exit gives (only those it located): timezone, geolocation, languages, locale
    (Chrome's on the profile's `os_name`), and with the device's `voices` their order with the language's voice first
    (the default)."""
    place = place or {}
    out: dict[str, Any] = {}
    if tz := place.get("timezone"):
        out["timezone"] = str(tz)
    lat, lon = place.get("latitude"), place.get("longitude")
    if isinstance(lat, int | float) and isinstance(lon, int | float):
        out["geolocation"] = {"latitude": float(lat), "longitude": float(lon), "accuracy": EXIT_ACCURACY}
    if (langs := languages_of(place.get("country_code"), engine, os_name)) is not None:
        tag = locale_of(place.get("country_code")) or langs[0]  # the system's language there (es-MX: es-419's Chrome)
        out["languages"] = langs
        out["locale"] = tag if engine == "webkit" else chrome_locale(tag, os_name)  # Safari keeps the region
        if langs[0] != tag:
            out["system_locale"] = tag  # its keyboard (emulation.keyboard_layout)
        if voices:  # a Mexican Mac's Paulina (es-MX), not es-419's
            out["speech_voices"] = system_voices(voices, tag, [tag], os_name if engine == "chromium" else None)
    return out
