"""Everything a page ties to a place follows the exit (lds.services.exit_locale): the exit country's
language and locale in each browser's own default form, its time zone and position."""

from lds.services import exit_locale as X


def test_a_country_gets_cldrs_likely_language_or_english_where_the_web_is_english():
    assert [X.locale_of(c) for c in ("DE", "fr", "BR", "PT", "CH", "CN", "TW", "UA", "KZ")] == [
        "de-DE", "fr-FR", "pt-BR", "pt-PT", "de-CH", "zh-CN", "zh-TW", "uk-UA", "ru-KZ"]  # fmt: skip
    assert X.locale_of("IN") == "en-IN" and X.locale_of("PH") == "en-PH"  # ENGLISH_WEB
    assert X.locale_of(None) is None and X.locale_of("ZZ") is None and X.locale_of("DEU") is None


def test_each_browser_gets_its_own_default_list():
    assert X.languages_of("DE") == ["de", "de-DE", "en-US", "en"]  # Chrome adds English; its UI language first
    assert X.languages_of("US") == ["en-US", "en"]
    assert X.languages_of("GB") == ["en-GB", "en-US", "en"]
    assert X.languages_of("DE", "webkit") == ["de-DE"]  # Safari: the locale; its header adds the base language
    # desktop Chrome: its UI locale's own list (IDS_ACCEPT_LANGUAGES), as Chrome 158 on macOS in each language
    mac = {cc: X.languages_of(cc, os_name="macos") for cc in ("DE", "ES", "MX", "JP", "CN", "SA", "IN", "RU", "AT")}
    assert mac == {"DE": ["de", "de-DE", "en-US", "en"], "ES": ["es", "es-ES"], "MX": ["es-419", "es"],
                   "JP": ["ja", "en-US", "en"], "CN": ["zh-CN", "zh"], "SA": ["ar", "en-US", "en"],
                   "IN": ["en-GB", "en-US", "en"], "RU": ["ru", "ru-RU", "en-US", "en"],
                   "AT": ["de", "de-DE", "en-US", "en"]}  # fmt: skip
    assert X.languages_of("JP", os_name="windows") == ["ja", "en-US", "en"]
    assert X.languages_of("AL", os_name="macos") == ["en-US", "sq-AL", "sq", "en"]  # no Albanian Chrome: its English
    assert X.languages_of("JP", os_name="android") == ["ja", "ja-JP", "en-US", "en"]  # Android's list, UI first
    assert X.languages_of("PE") == ["es-419", "es"]  # a profile presenting no other OS: this host's desktop Chrome
    got = X.exit_values({"country_code": "MX"}, os_name="windows")
    assert (got["languages"], got["locale"], got["system_locale"]) == (["es-419", "es"], "es-419", "es-MX")
    assert X.exit_values({"country_code": "DE"}, os_name="macos")["system_locale"] == "de-DE"
    assert "system_locale" not in X.exit_values({"country_code": "US"}, os_name="macos")


def test_navigator_language_is_the_intl_locale_for_every_exit():
    """A worker check of fingerprinting scripts fails unless WorkerNavigator.language equals the Intl locale (or
    the language list lists it), which in Chrome is its UI locale: Chrome's own start in German (de-DE, de beside
    Intl de) fails it, as a MacBook with ru-RU, ru does. Every
    exit puts the UI locale first (Safari's one language is its Intl locale); the US list stays Chrome's own."""
    for cc in sorted(X._regions()) + sorted(X.ENGLISH_WEB):
        for engine, os_name in (("chromium", "windows"), ("chromium", "macos"), ("chromium", "android"),
                                ("chromium", None), ("webkit", None)):  # fmt: skip
            got = X.exit_values({"country_code": cc}, engine, os_name=os_name)
            assert got["languages"][0] == got["locale"], (cc, engine, os_name, got)
            assert len(set(got["languages"])) == len(got["languages"])
            assert X.locale_of(cc) in [*got["languages"], got.get("system_locale")]  # the place stays in it
    assert X.exit_values({"country_code": "US"}, os_name="windows") == {"languages": ["en-US", "en"], "locale": "en-US"}


def test_exit_values_take_only_what_the_check_located():
    place = {"timezone": "Europe/Berlin", "latitude": 52.52, "longitude": 13.405, "country_code": "DE"}
    assert X.exit_values(place) == {
        "timezone": "Europe/Berlin", "geolocation": {"latitude": 52.52, "longitude": 13.405, "accuracy": 50.0},
        "languages": ["de", "de-DE", "en-US", "en"], "locale": "de", "system_locale": "de-DE"}  # fmt: skip
    assert X.exit_values({"timezone": "Asia/Tokyo"}) == {"timezone": "Asia/Tokyo"}
    assert X.exit_values(None) == {} and X.exit_values({"country_code": "JP"}, "webkit")["locale"] == "ja-JP"


def test_the_exit_languages_voice_is_the_default():
    """The device's voices with the exit language's first (Chrome's default; Safari's system voice):
    a regular voice of that language before Apple's novelty and Eloquence voices, else one of its base language, else
    the device's order; the verification expects the same order, and a WebKit session's voices follow it."""
    from lds.devicelab import engines
    from lds.devicelab.sessions import exit_rows

    mac = [{"name": "Милена", "lang": "ru-RU", "uri": "com.apple.voice.compact.ru-RU.Milena"},
           {"name": "Альберт", "lang": "en-US", "uri": "com.apple.speech.synthesis.voice.Albert"},
           {"name": "Eddy", "lang": "en-US", "uri": "com.apple.eloquence.en-US.Eddy"},
           {"name": "Саманта", "lang": "en-US", "uri": "com.apple.voice.compact.en-US.Samantha"},
           {"name": "Мелина", "lang": "el-GR", "uri": "com.apple.voice.compact.el-GR.Melina"},
           {"name": "Амели", "lang": "fr-CA", "uri": "com.apple.voice.compact.fr-CA.Amelie"}]  # fmt: skip
    names = lambda vs: [v["name"] for v in vs]  # noqa: E731
    assert names(X.default_voice_first(mac, "el-GR"))[:2] == ["Мелина", "Милена"]
    assert names(X.default_voice_first(mac, "en-US"))[0] == "Саманта"  # not a novelty or Eloquence voice
    assert names(X.default_voice_first(mac, "fr-FR"))[0] == "Амели"  # the base language's
    assert X.default_voice_first(mac, "ja-JP") is mac and X.default_voice_first([], "el-GR") == []
    got = X.exit_values({"country_code": "GR"}, "webkit", voices=mac)
    assert names(got["speech_voices"])[0] == "Мелина" and "speech_voices" not in X.exit_values({"country_code": "GR"})
    row = {"parameter": "capabilities.speech_voices", "requested": [{"name": v["name"]} for v in mac]}
    assert exit_rows([row], got, "webkit")[0]["requested"][0] == {"name": "Мелина"}
    from tests.unit.test_devicelab_engines import docs_of, iphone_doc, with_values

    phone = with_values(iphone_doc(), **{"capabilities.speech_voices": [{**v, "local": True, "default": True} for v in mac]})
    device = engines.session_device(docs_of(phone), {"speech_voices": got["speech_voices"]})
    assert names(device["speech_voices"])[:2] == ["Мелина", "Милена"]  # Safari's system voice first
    assert names(engines.session_device(docs_of(phone), {})["speech_voices"])[0] == "Милена"  # the capture's order


def test_chromes_intl_locale_is_its_ui_locale():
    """Chrome's Intl default locale is its UI locale, CheckAndResolveLocale's match among the build's locales
    (captures: ru-RU languages give "ru" on a Mac, cs-CZ "cs" on Android); Safari keeps the region (cs-CZ). Each value
    is what LDS Chromium 158 itself gave for the tag on Linux and Windows: English under en-001
    (Kenya, Nigeria, Ireland) is en-GB, but Philippine and Liberian en-US; Spanish outside es-419 (Equatorial Guinea) es;
    a script the region implies the build has no locale of (sr-ME: Latin, ms-CC: Arabic) en-US."""
    cases = {"ru-RU": "ru", "cs-CZ": "cs", "es-MX": "es-419", "es-AR": "es-419", "es-ES": "es", "es-GQ": "es",
             "en-KE": "en-GB", "en-NG": "en-GB", "en-IE": "en-GB", "en-PH": "en-US", "en-LR": "en-US", "en-CA": "en-GB",
             "en-IN": "en-GB", "en-AU": "en-GB", "en-GB": "en-GB", "en-US": "en-US", "pt-BR": "pt-BR", "pt-AO": "pt-PT",
             "zh-HK": "zh-TW", "zh-MO": "zh-TW", "zh-SG": "zh-CN", "zh-TW": "zh-TW", "fr-CA": "fr", "nb-NO": "nb",
             "fil-PH": "fil", "az-AZ": "en-US", "sr-RS": "sr", "sr-ME": "en-US", "ms-MY": "ms", "ms-CC": "en-US",
             "uk-UA": "uk", "ar-DZ": "ar", "de": "de", "pt": "pt-BR", "en": "en-US", "zh": "zh-CN", "no": "nb"}  # fmt: skip
    assert {tag: X.chrome_locale(tag) for tag in cases} == cases
    assert X.exit_values({"country_code": "KE"})["locale"] == "en-GB"
    # macOS: Cocoa's .lproj for the system language first (NSBundle on macOS 27.2): Canadian English en.lproj, en-US
    assert X.exit_values({"country_code": "CA"})["locale"] == "en-GB"
    assert X.exit_values({"country_code": "CA"}, os_name="macos")["locale"] == "en-US"
    assert [X.chrome_locale(t, "macos") for t in ("en-LK", "sr-ME", "en-KE", "ru-RU")] == ["en-GB", "sr", "en-GB", "ru"]
    assert X.exit_values({"country_code": "MX"})["locale"] == "es-419"
    assert X.exit_values({"country_code": "CZ"}, "webkit")["locale"] == "cs-CZ"


def test_a_network_voice_is_never_the_default():
    """Google's network voices (local False) never become the system voice: Chrome lists the OS's
    first, and fingerprinting scripts compare the default local voice's language with the Intl locale."""
    voices = [{"name": "Microsoft David - English (United States)", "lang": "en-US", "local": True},
              {"name": "Google Deutsch", "lang": "de-DE", "local": False},
              {"name": "Google русский", "lang": "ru-RU", "local": False}]  # fmt: skip
    assert X.default_voice_first(voices, "ru-RU") is voices  # no local Russian voice: the device's order
    assert X.default_voice_first(voices, "en-GB")[0]["name"].startswith("Microsoft David")


def test_a_windows_or_mac_class_speaks_the_profiles_language():
    """Without captured voices a Windows profile lists the speech pack of its language (the exit's
    with follow_exit), local and first, then Google's; a language without a pack keeps English Windows' voices; a Mac
    lists macOS's voices in its system language (the Russian list is a Russian Mac's), with its voice
    first."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig as Env

    def names(voices):
        return [v.name for v in voices]

    def first(env):
        voices = emulation.speech_voices(Env.model_validate(env))
        return (voices[0].name, voices[0].lang, voices[0].local) if voices else voices

    win = {"platform": "Win32", "client_hints": {"platform": "Windows"}}
    assert first({**win, "languages": ["de-DE", "de"]}) == ("Microsoft Hedda - German (Germany)", "de-DE", True)
    assert first({**win, "languages": ["ar-DZ", "ar"]}) == ("Microsoft Hoda - Arabic (Egypt)", "ar-EG", True)
    assert first({**win, "languages": ["es-AR", "es"]})[1] == "es-MX"  # Latin America's display language
    assert first({**win, "languages": ["he-IL", "he"]}) == ("Microsoft Asaf - Hebrew (Israel)", "he-IL", True)
    assert first({**win, "languages": ["uk-UA", "uk"]})[0] == "Microsoft David - English (United States)"
    assert first({**win, "languages": ["en-US", "en"]}) == ("Microsoft David - English (United States)", "en-US", True)
    # an exit's list starts with Chrome's UI locale (es, es-ES): the system's own tag picks the pack, Spain's not Mexico's
    assert first({**win, **X.exit_values({"country_code": "ES"}, os_name="windows")})[1] == "es-ES"
    assert emulation.windows_voices("en-US") == emulation.WINDOWS_VOICES
    de = emulation.windows_voices("de-DE")
    assert [v.name for v in de[:3]] == [f"Microsoft {n} - German (Germany)" for n in ("Hedda", "Katja", "Stefan")]
    assert de[3:] == emulation.GOOGLE_VOICES and not any(v.local for v in de[3:])
    chrome = {"platform": "macOS", "brands": [{"brand": "Google Chrome", "version": "158"}]}
    mac = {"platform": "MacIntel", "client_hints": chrome}
    voices = emulation.speech_voices(Env.model_validate({**mac, "languages": ["ru-RU", "ru"]}))
    assert voices[0].name == "Милена" and voices[-1] == emulation.GOOGLE_VOICES[-1]
    de = emulation.speech_voices(Env.model_validate({**mac, "languages": ["de-DE", "de"]}))  # live: was [] (blocked)
    assert de[0] == emulation.SpeechVoice(name="Anna", lang="de-DE") and "Eddy (Deutsch (Deutschland))" in names(de)
    assert len(de) == 180 + len(emulation.GOOGLE_VOICES) and de[180:] == emulation.GOOGLE_VOICES
    for tag, default in (("es-AR", "Paulina"), ("es-ES", "Mónica"), ("nb-NO", "Nora"), ("no", "Nora"),
                         ("zh-TW", "美佳"), ("zh", "婷婷"), ("en-GB", "Daniel"), ("en-US", "Samantha"),
                         ("bg-BG", "Samantha")):  # fmt: skip
        assert emulation.mac_voices(tag, False)[0].name == default, tag  # macOS offers no Bulgarian: English
    assert_google_names(emulation.GOOGLE_VOICES)
    # a snapshot's Mac names Google Chrome by its own brand (patch 0060), without a brand list: Google's voices too
    snap = {"platform": "MacIntel", "client_hints": {"platform": "macOS", "brand": "Google Chrome"}}
    voices = emulation.speech_voices(Env.model_validate({**snap, "languages": ["ru-RU", "ru"]}))
    assert voices[0].name == "Милена" and voices[-len(emulation.GOOGLE_VOICES) :] == emulation.GOOGLE_VOICES
    brave = {"platform": "MacIntel", "client_hints": {"platform": "macOS", "brand": "Brave"}}
    assert not any(not v.local for v in emulation.speech_voices(Env.model_validate({**brave, "languages": ["ru"]})))


MAC_CHROME_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/131.0.0.0 Safari/537.36")  # fmt: skip


def lab_doc(languages, mac=False, voices=None):
    """A Windows Chrome capture without voices (collector 1.3.0), in `languages`; `mac`: as a Mac's Chrome."""
    from tests.unit.test_device_surfaces import older

    doc = older("windows_chrome_nvidia")
    mac_values = {"os_family": "macos", "navigator_platform": "MacIntel", "user_agent": MAC_CHROME_UA,
                  "architecture": "arm", "os_version": "15.1.0"}  # fmt: skip
    for o in doc["observations"]:
        if o["name"] == "languages":
            o["value"] = languages
        elif mac and o["category"] == "platform" and o["name"] in mac_values:
            o["value"] = mac_values[o["name"]]
    if voices is not None:
        doc["observations"].append({"category": "capabilities", "name": "speech_voices", "value": voices,
                                    "status": "available", "method": "api"})  # fmt: skip
    return doc


def test_the_device_lab_plan_lists_the_class_voices_of_the_sessions_language():
    """the plan's class voices are the session's language's (presented() has the languages): a German
    Windows its speech pack (a session shows Hedda, not David), a Russian Mac macOS's Russian list then Google's
    (the snapshot's Mac presents Google Chrome by its brand). A capture of only Google's network voices on a Mac
    (Chrome listed the Mac's later, the old capture page took the list too early) is not the device's:
    the class list, never a network voice as the default. With follow_exit the exit's language decides the class row:
    a Mac in English shows a German exit macOS's German list (not an empty list, which pages read as blocked voices)."""
    from lds.devicelab.sessions import class_values, exit_rows
    from lds.runtime.browser import emulation
    from tests.unit.test_device_surfaces import plan

    def voices_row(doc):
        r, rows = plan(doc)
        return r, rows["capabilities.speech_voices"]

    _r, win = voices_row(lab_doc(["de-DE", "de"]))
    assert win.plan == "APPLY" and win.requested[0]["name"] == "Microsoft Hedda - German (Germany)"
    _r, mac = voices_row(lab_doc(["ru-RU", "ru"], mac=True))
    google = [v.model_dump() for v in emulation.GOOGLE_VOICES]
    assert mac.plan == "APPLY" and mac.requested[0]["name"] == "Милена" and mac.requested[-19:] == google
    truncated = [{**v, "default": not k} for k, v in enumerate(google)]  # ecdefcdd: "Google Deutsch" the default
    r, cut = voices_row(lab_doc(["ru-RU", "ru"], mac=True, voices=truncated))
    assert cut.plan == "APPLY" and cut.source is None and cut.requested == mac.requested, cut
    assert "only Google's 19 network voices" in cut.reason and "before 1.13.1" in cut.reason
    assert r.env.speech_voices is None
    # the same of a Windows by an old page; a current one waits for the system's, so this Windows has none
    old = lab_doc(["ru-RU", "ru"], voices=truncated)
    _r, cut = voices_row({**old, "collector_version": "1.13.0"})
    assert cut.source is None and cut.requested[0]["name"] == "Microsoft Irina - Russian (Russia)"
    server, bare = voices_row({**old, "collector_version": "1.13.1"})
    assert [v.name for v in server.env.speech_voices] == [v["name"] for v in google] and bare.source is not None
    _r, en = voices_row(lab_doc(["en-US", "en"], mac=True))
    assert en.plan == "APPLY" and en.requested[0]["name"] == "Samantha" and en.requested[-19:] == google
    env = r.env.model_dump(mode="json")
    rows = [en.model_dump(), mac.model_dump()]
    on, off = exit_rows(rows, {"languages": ["ru-RU", "ru"]}, "chromium", class_values({**env, "languages": ["ru"]}))
    assert on["plan"] == "APPLY" and on["requested"] == mac.requested and off["requested"] == mac.requested
    for row in exit_rows(rows, {"languages": ["de-DE", "de"]}, "chromium", class_values({**env, "languages": ["de"]})):
        assert row["plan"] == "APPLY" and row["requested"][0]["name"] == "Anna" and row["requested"][-19:] == google


def assert_google_names(voices):
    names = [v.name for v in voices]
    assert "Google\u00a0普通话（中国大陆）" in names and "Google 國語（臺灣）" in names  # as Chrome 158 names them


def test_the_keyboard_layout_is_the_profiles_languages():
    """Without a captured layout getLayoutMap() is the layout a person of the profile's language (the exit's
    with follow_exit) has on the OS it presents: Windows' own tables (the US one equals a Windows PC's capture),
    XKB's on Linux; US where the language's own layout is not Latin; a captured map and Android's empty one stay;
    macOS has no tables here (a US Mac keyboard). The agent types with the same map (lds.runtime.input)."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig as Env

    win = {"platform": "Win32", "client_hints": {"platform": "Windows"}}
    linux = {"platform": "Linux x86_64", "client_hints": {"platform": "Linux"}}

    def layout(base, *langs):
        return emulation.keyboard_layout(Env.model_validate({**base, "languages": list(langs)}))

    fr = layout(win, "fr-FR", "fr")
    assert (fr["KeyQ"], fr["KeyA"], fr["Digit1"], fr["KeyM"]) == ("a", "q", "&", ",")  # AZERTY
    tr = layout(win, "tr-TR", "tr")
    assert (tr["KeyI"], tr["Quote"]) == ("ı", "i")  # Turkish Q
    assert layout(win, "sv-SE", "sv")["Semicolon"] == "ö" and layout(win, "de-DE")["KeyY"] == "z"
    us = layout(win, "en-US", "en")
    assert us["IntlBackslash"] == "\\" and len(us) == 48  # as Chrome on Windows lists it
    assert layout(win, "ru-RU", "ru") == us and layout(win, "es-MX")["Semicolon"] == "ñ"
    assert layout(linux, "fr-FR")["KeyQ"] == "a" and layout(linux, "en-US")["IntlBackslash"] == "<"  # XKB's pc105
    ja = layout(win, "ja-JP", "ja")  # a JIS keyboard's tables (KBD106.DLL), with Chrome's ¥ and 半角/全角
    assert (ja["IntlYen"], ja["Backquote"], ja["BracketLeft"], ja["IntlRo"]) == ("¥", "半角/全角", "@", "\\")
    assert len(ja) == 49
    assert "IntlBackslash" not in ja and layout(linux, "ja-JP")["Backquote"] == "半角/全角"  # XKB's Zenkaku_Hankaku
    # each exit gets Windows' default input profile of its locale (New-WinUserLanguageList, Windows Server 2025)
    windows = emulation.keyboard_layouts()["windows"]
    for cc, klid in {"LU": "0000100C", "LI": "00000807", "AL": "0000041C", "XK": "0000041C", "MT": "0000043A",
                     "FO": "00000406", "GL": "00000406", "TM": "00000442", "SN": "00000488", "PY": "00000474",
                     "AD": "0000040A", "BV": "00000414", "AZ": "0000042C", "ME": "0000081A"}.items():  # fmt: skip
        assert layout(win, X.locale_of(cc)) == windows[klid], cc
        # with Chrome's own language list (de-DE for Liechtenstein's Chrome) the keyboard stays the country's
        got = X.exit_values({"country_code": cc}, os_name="windows")
        assert emulation.keyboard_layout(Env.model_validate({**win, **got})) == windows[klid], cc
    shifted = emulation.keyboard_layout(Env.model_validate({**win, "languages": ["fr-FR"]}), shift=True)
    assert (shifted["Digit1"], shifted["KeyQ"]) == ("1", "A")  # what the agent types AZERTY's digits with
    assert emulation.keyboard_layout(Env.model_validate({**win, "keyboard_layout": {"KeyA": "a"}})) == {"KeyA": "a"}
    android = {"platform": "Linux armv81", "mobile": True, "client_hints": {"platform": "Android", "mobile": True}}
    assert layout(android, "fr-FR") == {}
    mac = {"platform": "MacIntel", "client_hints": {"platform": "macOS"}}
    assert layout(mac, "fr-FR") == emulation.MAC_US_LAYOUT  # no macOS tables: a US Mac keyboard


def test_a_macs_own_voice_list_is_named_in_the_exit_language():
    """On Linux with a German exit a MacBook's captured list (a Russian Mac's 180 voices and Google's) kept its Russian
    names ("Eddy (немецкий (Германия))") while its camera was "MacBook Air-Kamera": a whole macOS list becomes the
    exit language's, Anna first; a list that is no macOS system list, and another OS, stay as captured."""
    from lds.devicelab.sessions import exit_rows
    from lds.runtime.browser import emulation

    ru = [{"name": v["name"], "lang": v["lang"], "local": True} for v in emulation.voice_classes()["macos"]["lists"]["ru"]]
    google = [{"name": "Google Deutsch", "lang": "de-DE", "local": False}]
    got = X.exit_values({"country_code": "DE"}, voices=ru + google, os_name="macos")["speech_voices"]
    assert got[0] == {"name": "Anna", "lang": "de-DE", "local": True} and got[-1] == google[0] and len(got) == 181
    assert "Eddy (Deutsch (Deutschland))" in {v["name"] for v in got}
    assert X.exit_values({"country_code": "RU"}, voices=ru + google, os_name="macos")["speech_voices"] == ru + google
    assert X.mac_voices_in(ru[1:], "de-DE") == ru[1:] and X.mac_voices_in(ru, "de-DE") != ru
    assert {v["name"] for v in X.exit_values({"country_code": "DE"}, voices=ru, os_name="windows")["speech_voices"]} == {
        v["name"] for v in ru}  # fmt: skip
    row = {"parameter": "capabilities.speech_voices", "requested": ru + google, "plan": "APPLY", "source": "x"}
    assert exit_rows([row], {"speech_voices": got}, "chromium")[0]["requested"] == got  # the session's names


def test_a_windows_pcs_own_speech_pack_is_the_exit_languages():
    """On a Windows host with a capture of an English Windows and a German exit, the device's David, Mark and Zira
    stayed with David the default beside the German Intl locale, which fingerprinting scripts mark (the default
    voice's language against the locale). A list that is exactly one speech pack becomes the exit language's pack (Hedda first, as the class), Google's
    voices as captured; a list that is no pack, and the pack's own language, stay as captured."""
    from lds.runtime.browser import emulation

    en = [{"name": n, "lang": "en-US", "local": True} for n in emulation.voice_classes()["windows"]["packs"]["en-US"]]
    google = [{"name": "Google Deutsch", "lang": "de-DE", "local": False}]
    got = X.exit_values({"country_code": "DE"}, voices=en + google, os_name="windows")["speech_voices"]
    assert [v["name"] for v in got[:3]] == [f"Microsoft {n} - German (Germany)" for n in ("Hedda", "Katja", "Stefan")]
    assert got[0]["lang"] == "de-DE" and got[3:] == google
    assert X.exit_values({"country_code": "US"}, voices=en, os_name="windows")["speech_voices"] == en
    assert X.windows_voices_in(en[1:], "de-DE") == en[1:]  # not a whole pack: the device's own
    assert X.exit_values({"country_code": "DE"}, voices=en, os_name="linux")["speech_voices"] == en


def test_an_android_phones_one_voice_is_the_exit_languages():
    """On Linux with a German exit: Chrome on Android lists one voice, its TTS default in the system's
    language, named by Android's ICU there; the English phone's "English United States" stayed beside Intl de, which
    fingerprinting scripts mark. A German phone's is "Deutsch Deutschland" (de_DE); other lists stay."""
    phone = [{"name": "English United States", "lang": "en_US", "local": True, "default": True, "uri": None}]
    got = X.exit_values({"country_code": "AT"}, voices=phone, os_name="android")["speech_voices"]
    assert got == [{"name": "Deutsch Österreich", "lang": "de_AT", "local": True, "default": True, "uri": None}]
    def first(cc, voices=phone):
        return X.exit_values({"country_code": cc}, voices=voices, os_name="android")["speech_voices"][0]

    assert first("RU")["name"] == "русский Россия" and first("IN")["lang"] == "en_IN" and first("US") == phone[0]
    two = [*phone, {"name": "Deutsch Deutschland", "lang": "de_DE", "local": True}]
    assert first("DE", two)["name"] == "Deutsch Deutschland"  # not Android's one-voice form: the language's first
    assert X.android_voices_in([{"name": "Samantha", "lang": "en-US", "local": True}], "de-DE")[0]["name"] == "Samantha"
