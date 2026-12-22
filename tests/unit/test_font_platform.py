"""Text as on the device's OS: the Android fonts.xml fontconfig, --lds-font-platform and its
rows, the generic families and the font file manifest, on synthetic font catalogues and snapshots. The browser's own
behaviour with them: tests/integration/test_native_font_platform.py and test_capture_page.py."""

import base64
import dataclasses
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from lds.devicelab.report import build_report
from lds.devicelab.resolve import APPLIED_REASON, GPU_CANVAS_TEXT, HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.platform import fontconfig
from lds.runtime.browser import android_fonts, emulation
from lds.schemas.environment import BrowserEnvironmentConfig, FontSet
from lds.services import font_presets
from lds.services.consistency import Context, validate

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
FEATURES = ["user_agent", "client_hints", "platform", "screen", "viewport"]
ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile Safari/537.36"
)


def face(family: str, weight: int = 400, italic: bool = False, index: int = 0) -> dict[str, Any]:
    return {"index": index, "family": family, "weight": weight, "italic": italic}


# A typical library: static Roboto files (not Android's variable one), Noto Serif, a CJK collection, emoji
CATALOG = {
    "/lib/Roboto-Regular.ttf": [face("Roboto")],
    "/lib/Roboto-Light.ttf": [face("Roboto", 300)],
    "/lib/Roboto-Bold.ttf": [face("Roboto", 700)],
    "/lib/NotoSerif-Regular.ttf": [face("Noto Serif")],
    "/lib/NotoSerif-Bold.ttf": [face("Noto Serif", 700)],
    "/lib/NotoSerifCJK-Regular.ttc": [
        face(f"Noto Serif CJK {r}", index=i) for i, r in enumerate(("JP", "KR", "SC", "TC"))
    ],
    "/lib/NotoColorEmoji.ttf": [face("Noto Color Emoji")],
    "/usr/share/fonts/NotoNaskhArabic-Regular.ttf": [face("Noto Naskh Arabic")],
}


def test_the_release_of_an_android_version():
    assert [android_fonts.release_for(v) for v in ("13.0.0", "14", "15.1", "16.0.0", "17.0.0", "", None, "9")] == [
        13, 14, 15, 16, 17, 17, 17, 13,
    ]  # fmt: skip
    assert android_fonts.parse(17) == android_fonts.parse(16)  # Android 17 ships Android 16's fonts.xml
    families, aliases = android_fonts.parse(16)
    named = [f.names[0] for f in families if f.names]
    assert named[:3] == ["sans-serif", "sans-serif-condensed", "serif"] and "monospace" in named
    assert {a.name: (a.to, a.weight) for a in aliases}["sans-serif-light"] == ("sans-serif", 300)


def test_fonts_xml_over_static_files_names_aliases_and_fallback_order():
    af = android_fonts.resolve(16, CATALOG)
    by_face = {p.rsplit("/", 1)[1] + f"#{i}": fams for (p, i), fams in af.faces.items()}
    # Android 16 draws every sans-serif weight from one variable Roboto-Regular.ttf: static files stand in by weight
    assert by_face["Roboto-Light.ttf#0"] == ["sans-serif"] and by_face["Roboto-Bold.ttf#0"] == ["sans-serif"]
    assert by_face["Roboto-Regular.ttf#0"] == ["sans-serif", "sans-serif-condensed"]
    assert by_face["NotoSerif-Regular.ttf#0"] == ["serif"]
    assert af.names == ["sans-serif", "sans-serif-condensed", "serif"]
    assert af.aliases["arial"] == "sans-serif" and af.aliases["times new roman"] == "serif"
    assert af.alias_weights["sans-serif-light"] == 300 and af.aliases["sans"] == "sans-serif"
    assert af.aliases["monospace"] == "sans-serif" and af.aliases["courier"] == "sans-serif"  # no file: a stand-in
    assert "DroidSansMono.ttf" in af.missing and "Roboto-Regular.ttf" not in af.missing
    assert set(af.families) >= {"sans-serif", "serif", "arial", "monospace"} and "Roboto" not in af.families
    # fallback: Han text in zh-CN takes the zh-Hans face first, Japanese the ja face; emoji its own tag
    zh, ja = af.by_lang["zh-cn"], af.by_lang["ja"]
    cjk = {fams[0]: p.rsplit("/", 1)[1] + f"#{i}" for (p, i), fams in af.faces.items() if "CJK" in p}
    assert cjk[zh[0]] == "NotoSerifCJK-Regular.ttc#2" and cjk[ja[0]] == "NotoSerifCJK-Regular.ttc#0"
    assert af.by_lang["und-zsye"] and af.fallback.index(af.by_lang["und-zsye"][0]) > 0
    assert af.fallback[-1].endswith("-serif##fallback")  # fallbackFor="serif" fonts: Skia's last pass


def test_local_finds_the_names_of_the_file_the_release_installs():
    """Chrome on Android's local() finds a face by the English full and PostScript name of the device's file
    (FontUniqueNameLookup), not by family: a Pixel 9a on Android 17 finds "Noto Sans Thai" but not "Noto Sans
    Hebrew", "Noto Sans Gujarati", "Noto Sans Khmer" or "Noto Sans CJK JP" (its files' full names end in "Regular":
    Hebrew 3.001, Gujarati 2.106, Khmer 2.004, CJK from NotoSansCJK-wght-400-900.otf.ttc), whatever copy the host
    has; a static stand-in for another weight of a variable file takes none."""
    names = {r: android_fonts.device_names(r) for r in (16, 17)}
    assert names[17]["NotoSansThai-Regular.ttf"] == [["Noto Sans Thai", "NotoSansThai"]]
    assert names[16]["NotoSansHebrew-Regular.ttf"] == [["Noto Sans Hebrew", "NotoSansHebrew"]]
    assert names[17]["NotoSansHebrew-Regular.ttf"] == [["Noto Sans Hebrew Regular", "NotoSansHebrew-Regular"]]
    assert names[17]["NotoSansKhmer-VF.ttf"][0][0] == "Noto Sans Khmer Regular"
    assert [n[0] for n in names[17]["NotoSansCJK-Regular.ttc"][:4]] == [
        f"Noto Sans CJK {r} Regular" for r in ("JP", "KR", "SC", "TC")
    ]
    cat = {**CATALOG, "/usr/share/fonts/NotoSansHebrew-Regular.ttf": [face("Noto Sans Hebrew")]}
    af = android_fonts.resolve(17, cat)
    by_face = {p.rsplit("/", 1)[1] + f"#{i}": own for (p, i), own in af.local.items()}
    assert by_face["NotoSansHebrew-Regular.ttf#0"] == [["Noto Sans Hebrew Regular", "NotoSansHebrew-Regular"]]
    assert by_face["Roboto-Regular.ttf#0"] == names[17]["Roboto-Regular.ttf"]
    assert "Roboto-Light.ttf#0" not in by_face and "Roboto-Bold.ttf#0" not in by_face
    assert by_face["NotoSerifCJK-Regular.ttc#2"] == [["Noto Serif CJK SC", "NotoSerifCJKsc-Regular"]]
    # a library file of fonts.xml's name: AOSP's (Android 16's, lds fonts fetch) takes Android 17's names; the
    # device's own (adb pull of a vendor's build) keeps its own
    for own, takes in (
        (["Noto Sans Hebrew", "NotoSansHebrew"], True),
        (["Noto Sans Hebrew", "NotoSansHebrewSEC"], False),
    ):
        hebrew = {**face("Noto Sans Hebrew"), "full": own[:1], "ps": own[1], "library": True}
        af = android_fonts.resolve(17, {**CATALOG, "/lib/NotoSansHebrew-Regular.ttf": [hebrew]})
        assert (("/lib/NotoSansHebrew-Regular.ttf", 0) in af.local) is takes, own
    # a file LDS put there itself (the provenance record: a fetch, an import or copy of this host's fonts) is
    # never the device's own, whatever its names (an Ubuntu copy of Noto Sans Thai must not shadow Android 17's)
    thai = {**face("Noto Sans Thai"), "full": ["Noto Sans Thai Regular"], "ps": "NotoSansThai-Regular", "library": True}
    for lds, takes in ((False, False), (True, True)):
        af = android_fonts.resolve(17, {**CATALOG, "/lib/NotoSansThai-Regular.ttf": [{**thai, "lds": lds}]})
        assert (("/lib/NotoSansThai-Regular.ttf", 0) in af.local) is takes, lds


def test_the_fallback_switch_is_fonts_xml_in_skias_order():
    """Patch 0053 (--lds-font-fallback): each family with a font here, by the name the fontconfig gives it, in Skia's
    order (a family, then the fonts it splits off for serif) with its lang tags and variant; every release with every
    file stays within what the browser's startup check accepts (LdsParseFontFallback)."""
    af = android_fonts.resolve(16, CATALOG)
    chain = json.loads(base64.b64decode(android_fonts.fallback_switch(af)))
    assert chain == af.chain and chain[0] == ["sans-serif", None, [], True]
    assert [c[0] for c in chain if c[1] is None] == af.names and {c[0] for c in chain if c[1] is not None} == set(
        af.fallback
    )
    naskh = next(c for c in chain if c[2] == ["und-Arab"])
    assert naskh[1:] == ["", ["und-Arab"], True]  # the elegant face; the compact (UI) one has no file here
    cjk = [c[2] for c in chain if c[2] and c[2][0] in ("zh-Hans", "zh-Hant", "ja", "ko")]
    assert cjk[:2] == [["zh-Hans"], ["zh-Hant", "zh-Bopo"]]  # fonts.xml's order, its own tags (not fontconfig's)
    assert any(c[2] == ["und-Zsye"] for c in chain)
    for release in android_fonts.RELEASES:
        families, _ = android_fonts.parse(release)
        files: dict[str, set[int]] = {}
        for fam in families:
            for f in fam.fonts:
                files.setdefault(f.file, set()).add(f.index)
        every = {f"/x/{n}": [face("X", index=i) for i in sorted(ix)] for n, ix in files.items()}
        full = android_fonts.resolve(release, every).chain
        assert 1 <= len(full) <= 512 and len(full) == len({c[0] for c in full}), release
        for name, fallback_for, langs, elegant in full:
            assert 1 <= len(name.encode()) <= 127 and (fallback_for is None or len(fallback_for) <= 31)
            assert len(langs) <= 8 and all(1 <= len(t) <= 35 for t in langs) and isinstance(elegant, bool)
        split = next(i for i, c in enumerate(full) if c[1] == "serif")
        assert full[split - 1][1] == "" and full[split - 1][2] == full[split][2]  # right after its family


def test_the_fontconfig_is_closed_and_renames_families(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    for name in ("Roboto-Regular.ttf", "NotoSerif-Regular.ttf"):
        (lib / name).write_bytes(b"\0")
    cat = {str(lib / "Roboto-Regular.ttf"): [face("Roboto")], str(lib / "NotoSerif-Regular.ttf"): [face("Noto Serif")]}
    conf = android_fonts.fontconfig(android_fonts.resolve(16, cat), tmp_path / "fc")
    assert "<include" not in conf and "/etc/fonts" not in conf
    links = sorted((tmp_path / "fc" / "android").resolve().iterdir())  # as fontconfig() writes them (Windows case)
    assert [p.resolve() for p in links] == [lib / "NotoSerif-Regular.ttf", lib / "Roboto-Regular.ttf"]
    assert f'<test name="file"><string>{links[1]}</string></test>' in conf
    assert '<edit name="family" mode="assign_replace"><string>sans-serif</string>' in conf
    assert '<test name="family"><string>sans-serif-light</string></test>' in conf and "<int>50</int>" in conf


@pytest.mark.skipif(not shutil.which("fc-match"), reason="needs fontconfig")
def test_fontconfig_resolves_android_names_to_the_files(tmp_path):
    src = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
    if not src.is_file():
        pytest.skip("needs fonts-liberation")
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(src, lib / "Roboto-Regular.ttf")
    # a host's file (not the font library's: there it would be the device's own, keeping its names)
    af = android_fonts.resolve(16, android_fonts.catalog(16, None, extra_dirs=(str(lib),)))
    conf = tmp_path / "fc" / "fonts.conf"
    conf.parent.mkdir()
    conf.write_text(android_fonts.fontconfig(af, conf.parent))

    def match(family: str) -> str:
        env = {"FONTCONFIG_FILE": str(conf), "PATH": "/usr/bin:/bin"}
        out = subprocess.run(["fc-match", "-f", "%{family}|%{file}", f":family={family}"], env=env, capture_output=True,
                             text=True, check=True).stdout  # fmt: skip
        return out

    for name in ("arial", "sans-serif", "Times New Roman", "monospace"):
        family, file = match(name).split("|")
        assert family.split(",")[0] == "sans-serif" and file.endswith("Roboto-Regular.ttf"), name
    listed = subprocess.run(["fc-list", "-f", "%{family}\n"], env={"FONTCONFIG_FILE": str(conf)}, capture_output=True,
                            text=True).stdout.split()  # fmt: skip
    assert listed == ["sans-serif,sans-serif-condensed"]  # no "Liberation Sans", no other font of this host

    def local(element: str, name: str) -> str:  # what local() asks fontconfig (FontConfigLocalMatching)
        return subprocess.run(["fc-list", "-f", "%{file}", f":{element}={name}"], env={"FONTCONFIG_FILE": str(conf)},
                              capture_output=True, text=True).stdout  # fmt: skip

    # the device file's names (Android 16's Roboto-Regular.ttf), not this copy's
    roboto = android_fonts.device_names(16)["Roboto-Regular.ttf"][0]
    assert local("fullname", roboto[0]).endswith("Roboto-Regular.ttf")
    assert local("postscriptname", roboto[1]).endswith("Roboto-Regular.ttf")
    assert not local("fullname", "Liberation Sans") and not local("postscriptname", "LiberationSans")


def env(**kw: Any) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig.model_validate(kw)


def test_the_identitys_text_platform_flags_prefs_and_system_font(monkeypatch):
    from lds.services import font_presets

    # a macOS or Windows identity without a set on another OS's host: its OS's preset (on its own OS's host, the host's
    # fonts: test_an_identity_of_this_hosts_os_resolves_against_this_hosts_fonts)
    monkeypatch.setattr(font_presets, "HOST_OS", "linux")
    android = env(user_agent=ANDROID_UA)
    mac = env(client_hints={"platform": "macOS", "platform_version": "15.0.0"})
    win = env(client_hints={"platform": "Windows", "platform_version": "15.0.0"})
    assert [emulation.font_platform(e) for e in (android, mac, win, env())] == ["android", "mac", "win", None]
    assert emulation.font_platform(env(user_agent=ANDROID_UA, font_platform="win")) == "win"
    assert "--lds-font-platform=android" in emulation.native_flags(android, frozenset({"font_platform"}))
    assert not any("font-platform" in f for f in emulation.native_flags(android, frozenset()))
    assert not any("font-platform" in f for f in emulation.native_flags(env(), frozenset({"font_platform"})))
    fonts = lambda e: emulation.profile_prefs(e, "allow")["webkit"]["webprefs"]["fonts"]  # noqa: E731
    assert fonts(mac)["serif"]["Zyyy"] == "Times" and fonts(mac)["fixed"]["Zyyy"] == "Menlo"
    assert fonts(win)["fixed"]["Zyyy"] == "Consolas" and fonts(win)["sansserif"]["Arab"] == "Segoe UI"
    assert fonts(mac)["sansserif"]["Arab"] == ""  # Windows' only: emptied (Blink drops it) when the identity changes
    # Chrome's pref names: Korean is Hang (a Kore pref does not exist), with each OS's per-script defaults
    assert fonts(mac)["standard"]["Hang"] == "Apple SD Gothic Neo" and "Kore" not in fonts(mac)["standard"]
    assert fonts(win)["sansserif"]["Deva"] == "Nirmala UI"
    # a family the identity's machine lacks is its script's standard family, which Chrome there draws: an English
    # Windows 11 has no GulimChe (Malgun Gothic, Hang's standard), the preset Mac no Devanagari font (Times, Common's);
    # a device's set with them keeps them (a Windows Server's: Gulim's file gives GulimChe)
    assert fonts(win)["fixed"]["Hang"] == "Malgun Gothic" and fonts(mac)["sansserif"]["Deva"] == "Times"
    server = env(**win.model_dump(exclude_unset=True), fonts={"families": ["Gulim", "Malgun Gothic", "Consolas"]})
    assert fonts(server)["fixed"]["Hang"] == "Gulimche"
    hi = env(**mac.model_dump(exclude_unset=True), fonts={"families": ["Times", "Kohinoor Devanagari", "Devanagari MT"]})
    assert (fonts(hi)["sansserif"]["Deva"], fonts(hi)["serif"]["Deva"]) == ("Kohinoor Devanagari", "Devanagari MT")
    # Chrome 158 on macOS in Japanese, Korean and Chinese (its UI locale's resources) draws these generics; a list
    # is its first family the machine has (",Osaka,BIZ UDGothic,Menlo": a stock Mac has neither)
    ja, ko, zh = (env(**mac.model_dump(exclude_unset=True), languages=[t]) for t in ("ja", "ko-KR", "zh-CN"))
    assert (fonts(ja)["sansserif"]["Zyyy"], fonts(ja)["serif"]["Zyyy"], fonts(ja)["fixed"]["Zyyy"]) == (
        "Hiragino Kaku Gothic ProN", "Hiragino Mincho ProN", "Menlo")  # fmt: skip
    assert fonts(zh)["standard"]["Zyyy"] == "PingFang SC"
    # zh-CN's cursive Kaiti SC is no stock font: Chrome draws its standard family
    assert fonts(ko)["serif"]["Zyyy"] == "AppleMyungjo" and fonts(zh)["cursive"]["Zyyy"] == "PingFang SC"
    # a key a set without Common's family gave (cursive.Jpan: no Apple Chancery) is emptied for every other start;
    # it stayed in Preferences, and a later ja session drew cursive in Hiragino where Chrome draws Apple Chancery
    bare = env(**mac.model_dump(exclude_unset=True), fonts={"families": ["Times", "Hiragino Kaku Gothic ProN"]})
    assert fonts(bare)["cursive"]["Jpan"] == "Hiragino Kaku Gothic ProN"
    assert fonts(mac)["cursive"]["Jpan"] == fonts(ja)["cursive"]["Jpan"] == ""
    assert fonts(env(**mac.model_dump(exclude_unset=True), languages=["ar"]))["serif"]["Zyyy"] == "Times New Roman"
    assert fonts(env(**mac.model_dump(exclude_unset=True), languages=["ru-RU"]))["serif"]["Zyyy"] == "Times"
    # Chrome for Testing 158 on Windows with --lang: no default for the UI locale's own script (ja: Jpan, ko: Hang,
    # ru and uk: Cyrl, whose lang="ru" monospace then is Consolas, not fixed.Cyrl's Courier New); a Japanese list is its
    # first family the identity has: on a Windows without the Japanese supplemental fonts (no Meiryo, Yu Mincho, MS
    # PMincho, BIZ UDGothic) Yu Gothic, MS Gothic and, none there, "Noto Serif JP", drawn in the standard Yu Gothic
    win_ja, win_ko, win_ru, win_de = (
        env(**win.model_dump(exclude_unset=True), languages=[t]) for t in ("ja-JP", "ko-KR", "ru-RU", "de-DE")
    )
    assert (fonts(win_ja)["standard"]["Zyyy"], fonts(win_ja)["serif"]["Zyyy"], fonts(win_ja)["fixed"]["Zyyy"]) == (
        "Yu Gothic", "Yu Gothic", "MS Gothic")  # fmt: skip
    assert fonts(win_ja)["standard"]["Jpan"] == "" and fonts(win)["standard"]["Jpan"] == "Yu Gothic"
    jp_pc = env(**win_ja.model_dump(exclude_unset=True), fonts={"families": ["Meiryo", "Yu Gothic", "BIZ UDGothic"]})
    assert (fonts(jp_pc)["standard"]["Zyyy"], fonts(jp_pc)["fixed"]["Zyyy"]) == ("Meiryo", "BIZ UDGothic")
    assert fonts(win_ko)["fixed"]["Zyyy"] == "Malgun Gothic" and fonts(win_ko)["fixed"]["Hang"] == ""
    # ko's cursive Gungsuh, missing there: each script's standard (Chrome's lang="ru" cursive is Times New Roman)
    assert (fonts(win_ko)["cursive"]["Zyyy"], fonts(win_ko)["cursive"]["Cyrl"]) == ("Malgun Gothic", "Times New Roman")
    assert (fonts(win_de)["fixed"]["Cyrl"], fonts(win_ru)["fixed"]["Cyrl"], fonts(win_ru)["fixed"]["Zyyy"]) == (
        "Courier New", "", "Consolas")  # fmt: skip
    assert fonts(android) is None and fonts(env()) is None  # Linux's own defaults, which Android shares
    assert emulation.system_font_family(android, ["sans-serif", "arial"]) == "sans-serif"
    # Chrome on Windows names Segoe UI whatever the set has (system-ui was serif)
    assert emulation.system_font_family(win, ["Arial"]) == "Segoe UI"
    assert emulation.system_font_family(mac, ["Times"]) is None  # a Mac's only a family the set has
    assert emulation.system_font_family(mac, ["SF Pro", "Times"]) == "SF Pro"
    assert emulation.platform_aliases(mac, ["SF Pro"]) == {"BlinkMacSystemFont": "SF Pro"}
    cache = Path("/p/fontconfig/cache")
    closed = emulation.fontconfig_conf(["Arial"], None, None, cache)
    assert "<include" not in closed and f"<cachedir>{cache}-" in closed  # its scan rules' own cache
    assert f"<cachedir>{cache}</cachedir>" in emulation.fontconfig_conf(None, None, cache=cache)  # the inventory
    assert f"<include>{fontconfig.system_conf()}</include>" in emulation.fontconfig_conf(["Arial"], None)


def ctx(features: tuple[str, ...] = ()) -> Context:
    return Context(runtime="chromium", isolation="process", build_version="157.0.8103.78", host="linux",
                   build_patch={"features": [*FEATURES, *features]})  # fmt: skip


def test_validator_rows_and_accuracy_per_platform():
    android, win = env(user_agent=ANDROID_UA), env(client_hints={"platform": "Windows", "platform_version": "15.0.0"})
    r = validate(android, ctx(("font_platform",)))
    assert r.params["font_platform"] == "NATIVE (LDS patch)" and r.accuracy["font_platform"] == "class"
    assert any(i["code"] == "font_platform" and i["level"] == "info" for i in r.issues)
    assert validate(win, ctx(("font_platform",))).accuracy["font_platform"] == "plausible"
    old = validate(android, ctx())
    assert old.params["font_platform"] == "UNSUPPORTED" and "font_platform" not in old.accuracy
    assert any(i["code"] == "font_platform_unsupported" and i["level"] == "warning" for i in old.issues)
    assert "font_platform" not in validate(env(), ctx(("font_platform",))).params  # a Linux identity: the host's


def snap(name: str, **values: Any) -> DeviceSnapshotDoc:
    d = json.loads((FIXTURES / f"{name}.json").read_text())
    for key, value in values.items():
        cat, n = key.split("__", 1)
        next(o for o in d["observations"] if (o["category"], o["name"]) == (cat, n))["value"] = value
    return DeviceSnapshotDoc.model_validate(d)


def host(features: tuple[str, ...] = (), **kw: Any) -> HostInfo:
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": [*FEATURES, *features]}
    return HostInfo("linux", build, True, {"Roboto", "Noto Serif", "Arial", "Calibri"}, **kw)


def rows(r: Any) -> dict[str, Any]:
    return {x.parameter: x for x in r.rows}


def test_device_lab_applies_the_android_release_fonts_xml_and_checks_the_session():
    doc = snap("android_chrome")  # Android 14
    af = android_fonts.resolve(14, CATALOG)
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc},
                host(("font_platform",), android_fonts={14: af}))  # fmt: skip
    assert r.env is not None and r.env.fonts == FontSet(families=af.families, aliases=af.aliases, android=14)
    by = rows(r)
    fam = by["fonts.families"]
    assert (fam.plan, fam.mechanism, fam.accuracy) == ("APPLY", "NATIVE", "class") and "Android 14" in fam.reason
    assert by["fonts.missing_files"].plan == "UNSUPPORTED" and "adb pull" in by["fonts.missing_files"].alternative
    plat = by["fonts.platform"]
    assert (plat.plan, plat.requested, plat.mechanism, plat.accuracy) == (
        "APPLY",
        "android",
        "NATIVE (LDS patch)",
        "class",
    )
    # the text probe compares the session with the device; this phone drew its canvas on its GPU
    assert (by["render.text_metrics"].plan, by["render.text_metrics"].reason) == ("APPLY", APPLIED_REASON["font_platform"])
    assert (by["render.canvas_text"].plan, by["render.canvas_text"].reason) == ("UNSUPPORTED", GPU_CANVAS_TEXT)
    assert by["fonts.coverage"].reason == APPLIED_REASON["fonts"]
    report = {x["parameter"]: x for x in build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)["rows"]}
    assert report["fonts.families"]["result"] == "APPLIED"  # the session saw the device's families
    assert report["fonts.platform"]["result"] == "INFO" and "render.text_metrics" in report["fonts.platform"]["reason"]
    assert report["render.text_metrics"]["result"] == report["fonts.coverage"]["result"] == "APPLIED"
    other = snap("android_chrome", fonts__families=["Arial", "DejaVu Sans"], fonts__coverage={"latin": False})
    report = {x["parameter"]: x for x in build_report(r.rows, other, r.env, "157.0.8103.78", None, None)["rows"]}
    assert report["fonts.families"]["result"] == report["fonts.coverage"]["result"] == "MISMATCH"


def test_android_device_names_refine_the_release_without_changing_its_fallback():
    cat = {
        **CATALOG,
        "/lib/NotoSansTelugu-VF.ttf": [face("Noto Sans Telugu")],
        "/lib/NotoSansGujarati-Regular.ttf": [face("Noto Sans Gujarati")],
    }
    stock = android_fonts.resolve(16, cat)
    doc = snap("android_chrome", platform__os_version="16.0.0", fonts__candidates=554,
               fonts__families=["Roboto", "Noto Sans Telugu", "sans-serif-light"])  # fmt: skip
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc},
                host(("font_platform",), android_fonts={16: stock}))  # fmt: skip
    fs = r.env.fonts
    assert fs.android_probe == ["Noto Sans Telugu", "sans-serif-light"]
    af = android_fonts.for_probe(stock, fs.android_probe)
    assert fs.families == af.families == rows(r)["fonts.families"].requested
    assert "sans-serif-medium" not in fs.aliases and "sans-serif-thin" not in af.alias_weights
    assert af.alias_weights["sans-serif-light"] == 300 and "sans-serif-black" in af.aliases
    assert af.local[("/lib/NotoSansTelugu-VF.ttf", 0)] == [["Noto Sans Telugu", "NotoSansTelugu-Regular"]]
    assert af.local[("/lib/NotoSansGujarati-Regular.ttf", 0)] == [["Noto Sans Gujarati Regular", "NotoSansGujarati"]]
    assert af.chain == stock.chain and af.faces == stock.faces
    assert "sans-serif-medium" in stock.aliases and stock == android_fonts.resolve(16, cat)
    assert "Roboto" not in af.aliases  # local() alone finds it: fonts.xml has no such family


def test_a_vendors_own_family_name_comes_from_the_captured_text_metrics():
    """A Pixel's CSS knows "Roboto" by name; a phone with fonts.xml's names alone does not."""
    stock = android_fonts.resolve(16, CATALOG)
    sans, mono = [569.36, 31, 8], [648.11, 31, 10]

    def aliases(**families):
        doc = snap("android_chrome", platform__os_version="16.0.0", fonts__candidates=595,
                   fonts__families=["Arial", "Roboto"])  # fmt: skip
        own = doc.obs("fonts", "families").model_copy(update={"name": "metrics", "value": {"families": families}})
        doc.observations.append(own)
        r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc},
                    host(("font_platform",), android_fonts={16: stock}))  # fmt: skip
        fs = r.env.fonts
        assert fs.aliases == android_fonts.for_probe(stock, fs.android_probe).aliases
        return fs.aliases

    assert aliases(Arial=sans, Monaco=mono, Roboto=sans)["Roboto"] == "sans-serif"
    assert "Roboto" not in aliases(Arial=sans, Monaco=mono)
    assert "Roboto" not in aliases(Arial=sans, Roboto=mono)  # another font: not one LDS can name


def test_device_lab_checks_desktop_font_files_against_the_library():
    faces = [{"family": "Arial", "style": "Regular", "postscript_name": "ArialMT", "sha256": "a" * 64},
             {"family": "Calibri", "style": "Regular", "postscript_name": "Calibri", "sha256": "b" * 64},
             {"family": "Segoe UI", "style": "Regular", "postscript_name": "SegoeUI", "sha256": "c" * 64}]  # fmt: skip
    doc = snap("windows_chrome_nvidia", fonts__faces=faces)
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc},
                host(("font_platform",), font_hashes={"a" * 64: "arial.ttf"}))  # fmt: skip
    by = rows(r)
    assert (by["fonts.files"].source, by["fonts.files"].requested) == (3, 1) and "1 of the device's 3" in by[
        "fonts.files"
    ].reason
    assert by["fonts.files_differ"].source == ["Calibri"]  # installed here, but not the device's file
    assert by["fonts.platform"].requested == "win" and by["fonts.platform"].accuracy == "plausible"
    assert by["render.text_metrics"].accuracy == "plausible"


async def test_an_android_identity_without_a_set_gets_its_fonts_xml_at_launch(tmp_path, monkeypatch):
    from lds.devicelab.fonts import FontLibrary
    from lds.services import font_presets

    seen: list[int] = []

    async def fake_set(release: int, library: Any) -> FontSet:
        seen.append(release)
        return FontSet(families=["sans-serif"], android=release)

    monkeypatch.setattr(font_presets, "android_font_set", fake_set)
    lib = FontLibrary(tmp_path)
    ch = {"platform": "Android", "platform_version": "15.0.0", "mobile": True}
    assert (await font_presets.platform_fonts(env(client_hints=ch), lib)).android == 15  # type: ignore[union-attr]
    assert await font_presets.platform_fonts(env(client_hints=ch, fonts={"families": ["Arial"]}), lib) is None
    assert await font_presets.platform_fonts(env(), lib) is None and seen == [15]


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
async def test_the_launch_writes_the_android_fontconfig_and_a_closed_desktop_one(tmp_path):
    from types import SimpleNamespace

    from lds.runtime.browser.manager import BrowserRuntimeManager

    src = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
    if not src.is_file():
        pytest.skip("needs fonts-liberation")
    (tmp_path / "data" / "fonts").mkdir(parents=True)
    shutil.copy(src, tmp_path / "data" / "fonts" / "Roboto-Regular.ttf")
    mgr = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path / "data"))
    procenv = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "c"),
               "XDG_CONFIG_HOME": str(tmp_path / "cfg")}  # fmt: skip
    android = FontSet(families=["sans-serif", "arial"], aliases={"arial": "sans-serif"}, android=16)
    conf, selected, fallback = await BrowserRuntimeManager._fontconfig(
        mgr, tmp_path / "p", env(user_agent=ANDROID_UA), android, procenv
    )
    text = Path(conf).read_text()
    assert selected == {} and json.loads(base64.b64decode(fallback or ""))[0] == ["sans-serif", None, [], True]
    assert "Android 16 fonts.xml" in text and "<include" not in text
    assert (tmp_path / "p" / "fontconfig" / "android").is_dir()
    win = env(client_hints={"platform": "Windows", "platform_version": "15.0.0"})
    fs = FontSet(families=["Liberation Sans"])
    conf, _, fallback = await BrowserRuntimeManager._fontconfig(mgr, tmp_path / "q", win, fs, procenv)
    text = Path(conf).read_text()
    assert "<include" not in text and f"<cachedir>{tmp_path / 'q' / 'fontconfig' / 'cache'}-" in text
    assert fallback is None  # Android's fallback order is for an Android set only
    assert emulation.default_family_rule("Arial") in text  # a worker's last-resort font is Windows'


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
def test_a_closed_set_shows_a_face_only_under_the_listed_names_it_has(tmp_path):
    """A face's other family names (on the Mac Avenir's "Avenir Medium", a localised one) are not families a page
    finds under CoreText or DirectWrite: in a closed set each face keeps only the profile's names it has, both when the
    profile lists two of them (Windows' "Segoe UI" and "Segoe UI Semibold"), and each rule set has its own cache."""
    out = subprocess.run(["fc-list", "--format", "%{file}|%{index}|%{family}\n"], capture_output=True,
                         text=True).stdout  # fmt: skip
    faces = [x.split("|") for x in out.splitlines() if x.count("|") == 2 and "," in x]
    face = next((f for f in faces if f[0].startswith(tuple(emulation.SYSTEM_FONT_DIRS))), None)
    if face is None:
        pytest.skip("no installed face with two family names")
    key, (first, extra, *_) = "|".join(face[:2]), face[2].split(",")

    def listed(families: list[str]) -> list[str]:
        conf = tmp_path / "fonts.conf"
        conf.write_text(emulation.fontconfig_conf(families, None, cache=tmp_path / "cache"))
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "FONTCONFIG_FILE": str(conf)}
        got = subprocess.run(["fc-list", "--format", "%{file}|%{index}|%{family}|%{namelang}\n"],
                             capture_output=True, text=True, env=env).stdout  # fmt: skip
        return [x.removeprefix(f"{key}|") for x in got.splitlines() if x.startswith(f"{key}|")]

    assert listed([first]) == [f"{first}|"]  # no other name, and the scratch element is gone
    assert listed([first, extra]) == [f"{first},{extra}|"]
    assert len(list(tmp_path.glob("cache-*"))) == 2


@pytest.mark.skipif(not shutil.which("fc-match"), reason="needs fontconfig")
async def test_a_linux_identitys_set_is_closed_with_its_generics_and_only_the_hosts_own_is_open(tmp_path):
    """An Android tablet's Chrome in desktop mode presents Linux: its captured set saw Cousine, Arimo and Tinos through
    this host's 30-metric-aliases.conf. Every set is closed but that of a profile that keeps this host's identity;
    Linux's generic families (Chrome's Monospace) resolve within it as this host orders them, not to its first font."""
    from types import SimpleNamespace

    from lds.runtime.browser.manager import BrowserRuntimeManager

    files = [Path("/usr/share/fonts/truetype/liberation") / f"Liberation{n}-Regular.ttf" for n in ("Sans", "Mono")]
    if not all(f.is_file() for f in [*files, Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]):
        pytest.skip("needs fonts-liberation and fonts-dejavu-core")
    mgr = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path / "data"))
    procenv = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "c"),
               "XDG_CONFIG_HOME": str(tmp_path / "cfg")}  # fmt: skip
    linux = env(user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0")
    fs = FontSet(families=["Arial", "Courier New", "DejaVu Sans"],
                 aliases={"Arial": "Liberation Sans", "Courier New": "Liberation Mono"})  # fmt: skip
    conf, _, _ = await BrowserRuntimeManager._fontconfig(mgr, tmp_path / "p", linux, fs, procenv)
    text = Path(conf).read_text()
    assert "<include" not in text and "<family>Cousine</family>" not in text  # no /etc/fonts rules
    hidden = {
        e.text for e in ET.fromstring(text).findall("match[@target='pattern']/test/string")
    }  # Skia's names (0037)
    assert {"Cousine", "Arimo", "Tinos", "Liberation Mono"} <= hidden and not hidden & {"Arial", "Courier New"}

    def match(name: str) -> str:  # fc-match's "-" starts a size: sans\-serif is the family
        fc = {**procenv, "FONTCONFIG_FILE": conf}
        return subprocess.run(["fc-match", "-f", "%{family[0]}", name], env=fc, capture_output=True, text=True).stdout

    assert match("monospace") == "Liberation Mono"  # without its alias DejaVu Sans, the set's first
    assert match("sans\\-serif") != "Liberation Mono"
    own, _, _ = await BrowserRuntimeManager._fontconfig(mgr, tmp_path / "q", env(), fs, procenv)  # this host itself
    assert f"<include>{fontconfig.system_conf()}</include>" in Path(own).read_text()


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
async def test_another_oses_identity_takes_its_oss_files_alone_once_imported(tmp_path, monkeypatch):
    """A Windows identity on a Mac host loaded the Mac's Symbol.ttf beside the user's Windows files
    (one family name, fontconfig took the higher fontversion). Once the library has the identity's OS's files, its
    closed set takes the library's alone, as a Device Lab session of such a device; without them this host's
    directories stay (its stand-ins)."""
    from types import SimpleNamespace

    from lds.devicelab import fonts
    from lds.runtime.browser.manager import BrowserRuntimeManager

    source = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
    if not source.is_file():
        pytest.skip("needs fonts-liberation")
    host_dir = tmp_path / "host"
    host_dir.mkdir()
    shutil.copyfile(source, host_dir / "LiberationSans-Regular.ttf")
    monkeypatch.setattr(emulation, "SYSTEM_FONT_DIRS", (str(host_dir),))
    monkeypatch.setattr(font_presets, "HOST_OS", "macos")  # a Windows identity here is another OS's
    library = tmp_path / "data" / "fonts"
    library.mkdir(parents=True)
    shutil.copyfile(source, library / "arial.ttf")
    mgr = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path / "data"))
    procenv = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "c"),
               "XDG_CONFIG_HOME": str(tmp_path / "cfg")}  # fmt: skip
    windows = env(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/158.0.0.0 Safari/537.36", platform="Win32")  # fmt: skip
    fs = FontSet(families=["Liberation Sans", "Consolas"], auto_substitute=True)

    async def dirs(root: str) -> list[str]:
        conf, _, _ = await BrowserRuntimeManager._fontconfig(mgr, tmp_path / root, windows, fs, procenv)
        return [e.text for e in ET.fromstring(Path(conf).read_text()).findall("dir")]

    assert await dirs("untagged") == [str(host_dir), str(library)]  # no Windows file known: this host's too
    fonts._write_json(library / fonts.PLATFORM_FILE, {"arial.ttf": {"platform": "windows", "how": "explicit",
                      "size": (library / "arial.ttf").stat().st_size,
                      "mtime_ns": (library / "arial.ttf").stat().st_mtime_ns}})  # fmt: skip
    assert fonts.platforms(library)["arial.ttf"] == ("windows", "explicit")
    assert await dirs("tagged") == [str(library)]  # the user's Windows files alone


def test_metric_substitutions_use_available_compatible_families_in_order():
    available = {"Arimo", "Liberation Sans", "Liberation Serif", "DejaVu Sans"}
    assert font_presets.metric_substitutions(available)["Arial"] == "Liberation Sans"
    assert font_presets.metric_substitutions(available - {"Liberation Sans"})["Arial"] == "Arimo"
    assert "Arial" not in font_presets.metric_substitutions({"ARIAL", *available})
    assert "Calibri" not in font_presets.metric_substitutions(available)
    # fontconfig's other-group fallback: no URW or GUST font here, so Helvetica takes Arial's Liberation Sans
    assert font_presets.metric_substitutions({"Liberation Sans"})["Helvetica"] == "Liberation Sans"
    assert font_presets.metric_substitutions({"Nimbus Mono PS"})["Courier New"] == "Nimbus Mono PS"


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
async def test_automatic_substitutions_keep_manual_and_pinned_families(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from lds.runtime.browser.manager import BrowserRuntimeManager

    source = Path("/usr/share/fonts/truetype/liberation")
    names = ("LiberationSans-Regular.ttf", "LiberationMono-Regular.ttf", "LiberationSerif-Regular.ttf")
    if not all((source / name).is_file() for name in names):
        pytest.skip("needs fonts-liberation")
    library = tmp_path / "fonts"
    library.mkdir()
    for name in names:
        shutil.copyfile(source / name, library / name)
    monkeypatch.setattr(emulation, "SYSTEM_FONT_DIRS", ())
    font_set = FontSet(
        families=["Arial", "Courier New", "Times New Roman", "No Known Match"],
        aliases={"courier new": "Liberation Sans"},
        auto_substitute=True,
        faces=[{"family": "Times New Roman", "postscript_name": "TimesNewRoman", "sha256": "0" * 64}],
    )
    mgr = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    procenv = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "c"),
               "XDG_CONFIG_HOME": str(tmp_path / "cfg")}  # fmt: skip
    conf, substitutions, _ = await BrowserRuntimeManager._fontconfig(
        mgr, tmp_path / "p", env(font_platform="mac"), font_set, procenv
    )
    assert substitutions == {"Arial": "Liberation Sans", "No Known Match": "Liberation Sans"}  # measured as present
    rules = ET.parse(conf).findall("match[@target='pattern']")
    aliases = {m.findtext("test/string"): m.findtext("edit/string") for m in rules if m.find("edit[@mode='prepend']") is not None}
    assert aliases["courier new"] == "Liberation Sans"
    assert "Times New Roman" not in aliases


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
def test_script_substitutes_answer_local_only_under_the_captured_names(tmp_path):
    directory = Path("/usr/share/fonts/truetype/liberation")
    if not (directory / "LiberationSans-Regular.ttf").exists():
        pytest.skip("needs fonts-liberation")
    conf = tmp_path / "fonts.conf"
    aliases = {"Script A": "Liberation Sans", "Script B": "Liberation Sans", "Other": "Liberation Sans"}
    conf.write_text(emulation.fontconfig_conf(list(aliases), directory, aliases, cache=tmp_path / "cache",
                                             library_only=True, local_aliases=["Script A", "Script B"]))

    def files(full):
        out = subprocess.check_output(["fc-list", "-f", "%{file}:%{postscriptname}\n", f":fullname={full}"],
                                      env={"FONTCONFIG_FILE": str(conf)}, text=True)
        return out.splitlines()

    assert files("Script A") == files("Script B") == [str(directory / "LiberationSans-Regular.ttf") + ":"]
    assert files("Other") == files("Liberation Sans") == []

    doc = snap("windows_chrome_nvidia", fonts__method="probe", fonts__complete=False, fonts__families=["Arial", "Webdings"])
    h = host(library_families={"Liberation Sans", "Noto Sans Symbols"})
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc}, h)
    assert r.env.fonts.local_aliases == ["Webdings"]
    assert r.env.fonts.aliases["Webdings"] == "Noto Sans Symbols"


def test_windows_suffix_lookup_respects_negative_family_probes():
    h = host(library_families={"Liberation Sans", "Roboto"})
    cfg = LabProfileCreate(name="p", source_snapshot_id="s1")
    features = frozenset({"font_platform", "font_suffix_exclusions"})

    def profile(method="probe", count=595, extra=()):
        doc = snap("windows_chrome_nvidia", fonts__method=method, fonts__candidates=count,
                   fonts__families=["Arial", "Arial Narrow", "Roboto", *extra])
        return resolve(cfg, {"s1": doc}, h).env

    e = profile()
    flag = "--lds-font-suffix-exclusions=Arial Black,Roboto Condensed"
    assert flag in emulation.native_flags(e, features)
    assert flag not in emulation.native_flags(e, features - {"font_suffix_exclusions"})
    assert profile(extra=["Roboto Condensed"]).fonts.windows_suffix_exclusions == ["Arial Black"]
    assert profile("local_font_access").fonts.windows_suffix_exclusions == []
    assert profile(count=100).fonts.windows_suffix_exclusions == []


def test_diagnostics_lfa_check_ignores_hidden_local_aliases():
    from lds.diagnostics.service import _fonts_match

    fs = FontSet(
        families=["Liberation Sans", "Webdings"],
        aliases={"Webdings": "Noto Sans Symbols"},
        local_aliases=["Webdings"],
    )
    e = env(fonts=fs, font_platform="win")
    fc = [["Liberation Sans"], ["Webdings", "Noto Sans Symbols"]]
    same = _fonts_match(e, {"fonts": {"method": "local_font_access"}, "fontconfig": fc})
    assert same(["Liberation Sans"], None) is True
    assert same(["Liberation Sans", "Webdings"], None) is False
    assert same([], None) is False

    all_aliased = FontSet(
        families=["Arial", "Webdings"],
        aliases={"Arial": "Liberation Sans", "Webdings": "Noto Sans Symbols"},
        local_aliases=["Webdings"],
    )
    same_all = _fonts_match(
        env(fonts=all_aliased, font_platform="win"),
        {"fonts": {"method": "local_font_access"}, "fontconfig": [["Liberation Sans"], ["Webdings", "Noto Sans Symbols"]]},
    )
    assert same_all([], None) is True
    assert same_all(["Webdings"], None) is False


@pytest.mark.skipif(not shutil.which("fc-pattern"), reason="needs fontconfig")
def test_desktop_aliases_keep_the_spaces_in_the_family_name(tmp_path):
    from lds.diagnostics.service import _fonts_match

    fs = FontSet(families=["Yu Gothic"], aliases={"Yu Gothic": "Noto Sans CJK JP"})
    conf = tmp_path / "fonts.conf"
    conf.write_text(emulation.fontconfig_conf(fs.families, None, fs.aliases, cache=tmp_path / "c", script_fallback=True))

    def first(name):
        return subprocess.check_output(["fc-pattern", "-c", "-f", "%{family[0]}", name],
                                       env={"FONTCONFIG_FILE": str(conf)}, text=True)

    assert first("YU GOTHIC") == "Noto Sans CJK JP"
    assert first("YuGothic") == "YuGothic"
    probe = {"method": "probe", "candidates": ["Yu Gothic", "YuGothic"]}
    same = _fonts_match(env(fonts=fs, font_platform="win"), {"fonts": probe, "fontconfig": [["Noto Sans CJK JP"]]})
    assert same(["Yu Gothic"], None) is True
    assert same(["Yu Gothic", "YuGothic"], None) is False


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
async def test_chromium_pins_one_face_and_doctor_detects_a_changed_file(tmp_path):
    from types import SimpleNamespace

    from lds.devicelab.fonts import digests
    from lds.diagnostics.service import font_manifest_check
    from lds.runtime.browser.manager import BrowserRuntimeManager

    source = Path("/usr/share/fonts/truetype/liberation")
    regular = source / "LiberationSans-Regular.ttf"
    bold = source / "LiberationSans-Bold.ttf"
    if not (regular.is_file() and bold.is_file()):
        pytest.skip("needs fonts-liberation")

    library = tmp_path / "fonts"
    library.mkdir()
    pinned = library / regular.name
    shutil.copyfile(regular, pinned)
    shutil.copyfile(bold, library / bold.name)
    font_set = FontSet(
        families=["Liberation Sans"],
        faces=[
            {
                "family": "Liberation Sans",
                "postscript_name": "LiberationSans",
                "sha256": next(digest for digest, path in digests(library).items() if path == pinned.name),
            }
        ],
    )
    manager = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    profile = tmp_path / "profiles" / "sample"
    config, _, _ = await BrowserRuntimeManager._fontconfig(
        manager,
        profile,
        BrowserEnvironmentConfig(fonts=font_set),
        font_set,
        {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        },
    )

    visible = subprocess.run(
        ["fc-list", "-f", "%{file}\n"],
        env={"FONTCONFIG_FILE": config},
        capture_output=True,
        check=True,
        text=True,
    )
    assert visible.stdout.splitlines() == [str(pinned)]
    assert font_manifest_check(profile.parent, library)[0] == "ok"
    shutil.copyfile(bold, pinned)
    status, message, _tip = font_manifest_check(profile.parent, library)
    assert status == "warning" and "LiberationSans" in message


def test_a_device_family_without_an_open_twin_is_measured_as_present_through_its_kind():
    """A missing device family takes the most similar installed family (metric-compatible first,
    then its nearest open design, then a family of the device's own set of its kind and the kind's parents, a script's
    kind its open family), named with how it was chosen."""
    from lds.services.font_presets import font_kind, similar_substitutions

    here = {"Liberation Sans", "Liberation Serif", "Liberation Mono", "DejaVu Sans", "DejaVu Sans Mono", "Z003",
            "Noto Sans CJK JP", "Noto Color Emoji"}  # fmt: skip
    got = similar_substitutions(["Helvetica", "Helvetica Neue", "Menlo", "Lucida Grande", "Apple Chancery",
                                 "PingFang SC", "Hiragino Mincho ProN", "Apple Color Emoji", "Geeza Pro", "Didot",
                                 "Some Private Font"], here)  # fmt: skip
    assert got == {
        "Helvetica": ("Liberation Sans", "metric"),
        "Helvetica Neue": ("Liberation Sans", "sans"),
        "Menlo": ("DejaVu Sans Mono", "mono"),
        "Lucida Grande": ("Liberation Sans", "humanist"),  # the set's own stand-in (Helvetica's), not DejaVu Sans
        "Apple Chancery": ("Z003", "script"),
        "PingFang SC": ("Noto Sans CJK JP", "sc"),
        "Hiragino Mincho ProN": ("Noto Sans CJK JP", "jp-serif"),
        "Apple Color Emoji": ("Noto Color Emoji", "emoji"),
        "Geeza Pro": ("Liberation Sans", "arabic"),
        "Didot": ("Liberation Sans", "serif"),  # the set has no serif stand-in: its sans one
        "Some Private Font": ("Liberation Sans", "sans"),
    }  # fmt: skip
    assert similar_substitutions(["Times", "Didot"], here)["Didot"] == ("Liberation Serif", "serif")
    # an installed family is never substituted, nor stands in for another (its metric twin still draws Helvetica)
    assert similar_substitutions(["Liberation Sans", "Helvetica", "Didot"], here) == {"Helvetica": ("Liberation Sans",
                                                                                                    "metric")}
    assert font_kind("SF Mono") == "mono" and font_kind("Kohinoor Devanagari") == "devanagari"
    assert font_kind("sans-serif-light") == "sans" and font_kind("serif-monospace") == "mono"  # fonts.xml names
    assert similar_substitutions(["Helvetica Neue"], {"Noto Sans Adlam"}) == {}  # no Latin family here: stays missing


def test_a_missing_family_resolves_within_the_identitys_own_set():
    """A Windows identity on Linux drew Consolas, Cascadia Code and Mono in the host's DejaVu Sans Mono, a font no
    Windows PC has. A missing Latin family takes the identity's own family of its kind (Consolas from the user's files,
    else Courier New's metric-compatible stand-in), whatever else of that kind the host has; a script's family (emoji,
    CJK) still takes an open font of its script where the identity has none."""
    from lds.services.font_presets import PRESETS, similar_substitutions

    windows = next(p["families"] for p in PRESETS if p["id"] == "windows-11")
    host = {"DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif", "Liberation Sans", "Liberation Serif",
            "Liberation Mono", "Noto Color Emoji", "Noto Sans CJK SC", "Z003", "URW Gothic", "P052"}  # fmt: skip
    got = similar_substitutions(windows, host)
    assert {got[f][0] for f in ("Consolas", "Cascadia Code", "Cascadia Mono", "Lucida Console")} == {"Liberation Mono"}
    assert got["Courier New"] == ("Liberation Mono", "metric")
    assert {got[f][0] for f in ("Verdana", "Tahoma", "Segoe UI", "Comic Sans MS", "Impact")} == {"Liberation Sans"}
    assert {got[f][0] for f in ("Georgia", "Constantia", "Segoe Script")} == {"Liberation Serif"}
    assert got["Palatino Linotype"] == ("P052", "metric")  # URW's metric-compatible Palatino
    assert got["Segoe UI Emoji"][0] == "Noto Color Emoji" and got["Microsoft YaHei"][0] == "Noto Sans CJK SC"
    assert not {"DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif", "Z003", "URW Gothic"} & {
        t for t, _how in got.values()}
    # with the user's Windows files (the library's alone, manager._fontconfig): a family they lack stays missing (drawn
    # as on a Windows without it), never in another family of the set (a width probe would miss that one)
    files = {"Arial", "Consolas", "Courier New", "Segoe UI", "Times New Roman", "Segoe UI Symbol", "Segoe MDL2 Assets"}
    got = similar_substitutions(windows, files)
    assert "Cascadia Code" not in got and "Verdana" not in got
    # a capture that lists HoloLens MDL2 Assets gets its nearest design; the preset has none: a width probe finds no
    # such family on a Windows 11 PC
    assert "HoloLens MDL2 Assets" not in windows
    assert similar_substitutions(["HoloLens MDL2 Assets"], files)["HoloLens MDL2 Assets"] == ("Segoe MDL2 Assets",
                                                                                               "symbol")  # fmt: skip
    # the same on a Mac host (its own fonts there, no open ones): never the Mac's Menlo
    mac = similar_substitutions(windows, files | {"Menlo", "Helvetica", "Apple Chancery"})
    assert "Cascadia Code" not in mac and "Menlo" not in {t for t, _how in mac.values()}


def test_a_variable_fonts_weight_range_is_read():
    """fc-query gives a variable font's weight as a range (a Mac's SF: "[0 215]"); a font library with one broke every
    session (ValueError in android_fonts._faces)."""
    from lds.runtime.browser.android_fonts import _weight

    assert [_weight(x) for x in ("80", "200", "[0 215]", "[100 200]", "[0 50]", "")] == [80, 200, 80, 100, 50, 80]


def test_kefa_is_drawn_by_kefa_iii():
    """macOS 26 has only Kefa III and answers "Kefa"; with the Mac's files in the library, "Kefa" renders in it (a
    Mac font that fingerprinting font probes count)."""
    from lds.services.font_presets import similar_substitutions

    assert similar_substitutions(["Kefa"], {"Kefa III", "Noto Sans Ethiopic"}) == {"Kefa": ("Kefa III", "ethiopic")}


def test_lds_reads_fonts_through_the_utf16_fontconfig_whatever_the_engine(tmp_path, monkeypatch):
    """With both LDS engines on a Windows host the font accounting went through the WebKit prefix's GStreamer
    fontconfig-1.dll, whose FindFirstFileA and _open take LDS's UTF-8 paths in the ANSI code page; the Chromium
    build's lds_fontconfig.dll (win-0033, UTF-16) answers whenever it is installed, its fonts.conf with it."""
    from lds.platform import fontconfig
    from lds.runtime import webkit
    from lds.runtime.browser import discovery

    wk = tmp_path / "wk" / "gstreamer" / "bin" / "fontconfig-1.dll"
    cr = tmp_path / "opt" / "lds-chromium-158.0.8127.88" / "lds_fontconfig.dll"
    wk.parent.mkdir(parents=True)
    wk.touch()
    monkeypatch.setattr(webkit, "WINDOWS", True)
    monkeypatch.setattr(webkit, "prefix", lambda: tmp_path / "wk")
    monkeypatch.setattr(discovery, "WIN_OPT", tmp_path / "opt")
    monkeypatch.setattr(fontconfig.sys, "platform", "win32")
    fontconfig.library_path.cache_clear()
    try:
        assert fontconfig.library_path() == wk  # WebKit alone: its library
        cr.parent.mkdir(parents=True)
        cr.touch()
        fontconfig.library_path.cache_clear()
        assert fontconfig.library_path() == cr
        assert fontconfig.system_conf() == str(cr.parent / "fonts" / "fonts.conf")
        # the newest build by version, never a kept copy: by name .88 came after .107
        for name in ("lds-chromium-158.0.8127.107", "lds-chromium-158.0.8127.107.old", "lds-chromium-159.0.1.2-candidate"):
            (tmp_path / "opt" / name).mkdir()
            (tmp_path / "opt" / name / "lds_fontconfig.dll").touch()
        fontconfig.library_path.cache_clear()
        assert fontconfig.library_path() == tmp_path / "opt" / "lds-chromium-158.0.8127.107" / "lds_fontconfig.dll"
    finally:
        fontconfig.library_path.cache_clear()


def test_segoe_ui_is_drawn_at_its_width_where_its_file_is_missing():
    """A Windows identity on Linux or macOS without Segoe UI measured system-ui 162 px (DejaVu Sans, the
    humanist kind's first) where Windows gives 147.86: Selawik (metric-compatible) when present, else Arial's metrics
    (144.02), never the wide humanist fonts."""
    from lds.services.font_presets import similar_substitutions

    linux = {"DejaVu Sans", "Noto Sans", "Liberation Sans"}
    assert similar_substitutions(["Segoe UI"], linux) == {"Segoe UI": ("Liberation Sans", "humanist")}
    assert similar_substitutions(["Segoe UI"], {*linux, "Selawik"})["Segoe UI"][0] == "Selawik"
    assert similar_substitutions(["Segoe UI Variable"], {"Helvetica", "Verdana"})["Segoe UI Variable"][0] == "Helvetica"


def test_another_oses_identity_without_a_set_gets_that_oses_preset(monkeypatch):
    """No profile shows this host's fonts under their own names: an identity of another OS without a set gets its
    OS's preset (closed, substitutes under the device's names); this host's own OS keeps its fonts, Android its
    fonts.xml (platform_fonts)."""
    mac_ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0"
    monkeypatch.setattr(font_presets, "HOST_OS", "linux")
    mac = font_presets.identity_fonts(env(user_agent=mac_ua))
    assert mac and mac.auto_substitute and "Helvetica Neue" in mac.families and mac.android is None
    assert (
        font_presets.identity_fonts(env()) is None and font_presets.identity_fonts(env(user_agent=ANDROID_UA)) is None
    )
    assert font_presets.identity_fonts(env(user_agent=mac_ua, fonts={"families": ["Arial"]})) is None
    linux = env(client_hints={"platform": "Linux"})
    assert font_presets.identity_fonts(linux) is None
    monkeypatch.setattr(font_presets, "HOST_OS", "windows")
    assert font_presets.identity_fonts(env(client_hints={"platform": "Windows"})) is None
    assert "Liberation Sans" in font_presets.identity_fonts(linux).families  # type: ignore[union-attr]


def test_android_fonts_are_portable(tmp_path, monkeypatch):
    """Windows and macOS have no fc-query: the catalog asks fontconfig's library (lds.platform.fontconfig.query) and
    searches this OS's font directories; a link the OS refuses becomes a hard link, else a copy; the scan rule names
    the file as fontconfig does (its path as written: Windows' with "\\")."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "Roboto-Regular.ttf").write_bytes(b"\0")
    asked = []

    def query(path: str, fmt: str) -> str:
        asked.append(path)
        return "0|80|0|Roboto-Regular|Roboto|Roboto\n"

    android_fonts._faces.cache_clear()
    monkeypatch.setattr(android_fonts.platform_fc, "query", query)
    assert android_fonts.SYSTEM_DIRS == fontconfig.SYSTEM_FONT_DIRS == emulation.SYSTEM_FONT_DIRS
    cat = android_fonts.catalog(16, lib, extra_dirs=())
    assert asked == [str(lib / "Roboto-Regular.ttf")] and cat[asked[0]][0]["family"] == "Roboto"

    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("no symlink right")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    monkeypatch.setattr(android_fonts.os, "link", refuse)
    conf = android_fonts.fontconfig(android_fonts.resolve(16, cat), tmp_path / "fc")
    copy = next((tmp_path / "fc" / "android").iterdir())
    assert not copy.is_symlink() and copy.read_bytes() == b"\0"
    assert f'<test name="file"><string>{copy.resolve()}</string></test>' in conf
    android_fonts._faces.cache_clear()


def test_windows_host_fonts_get_directwrite_names_of_named_instances(tmp_path):
    """A Windows profile without a font set: a variable font's named instance gets the family DirectWrite gives it
    (a font list of fingerprinting pages expects "Sitka Small", as real Chrome finds it); weight, width and slope
    words add none, nor a name fontconfig already has; a static face whose family ends in such words also has the
    family without them where no face has it ("Franklin Gothic"); the configuration is the build's with a
    cache per rule set."""
    fc_list = "\n".join([
        r"C:\Windows\fonts\SitkaVF.ttf|Sitka,Sitka Text|Text,Small Bold|True",
        r"C:\Windows\fonts\SitkaVF.ttf|Sitka,Sitka Text|Text,Small|True",
        r"C:\Windows\fonts\SitkaVF.ttf|Sitka,Sitka Text|Text,Text Bold|True",  # "Sitka Text": fontconfig has it
        r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable|Regular,Semibold Display|True",
        r"C:\Windows\fonts\bahnschrift.ttf|Bahnschrift|SemiLight SemiCondensed|True",  # WWS words only
        r"C:\Windows\fonts\SitkaVF.ttf|Sitka,Sitka Text|Text|False",  # the variable face itself
        r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable|Regular,Regular Small|True",
        r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable|Regular,Regular Display|True",
        r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable|Regular,Bold Text|True",  # no Regular Text: the default's
        r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable|Regular|False",  # its default face
        r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable||False",  # its variable face
        r"C:\Windows\fonts\framd.ttf|Franklin Gothic Medium|Regular|False",  # WWS family "Franklin Gothic"
        r"C:\Windows\fonts\ariblk.ttf|Arial Black|Regular|False",  # "Arial": fontconfig has it
        r"C:\Windows\fonts\arial.ttf|Arial|Regular|False",
    ])  # fmt: skip
    rules = emulation.windows_instance_rules(fc_list)
    added = [m.group(1) for m in re.finditer(r'mode="append_last"><string>([^<]+)<', rules)]
    assert added == ["Sitka Small", "Sitka Small", "Segoe UI Variable Display", "Segoe UI Variable Small",
                     "Segoe UI Variable Display", "Segoe UI Variable Text", "Franklin Gothic"]  # fmt: skip
    assert '<test name="style"><string>Small Bold</string></test>' in rules
    system = tmp_path / "fonts" / "fonts.conf"
    system.parent.mkdir()
    system.write_text('<fontconfig>\n\t<dir>WINDOWSFONTDIR</dir>\n\t<include ignore_missing="yes">conf.d</include>\n'
                      "\t<cachedir>LOCAL_APPDATA_FONTCONFIG_CACHE</cachedir>\n</fontconfig>\n")  # fmt: skip
    conf = emulation.windows_host_fontconfig(system, tmp_path / "cache", rules)
    root = ET.fromstring(conf)
    assert [x.text for x in root.iter("include")] == [str(tmp_path / "fonts" / "conf.d")]
    assert [x.text for x in root.iter("cachedir")] == [f"{tmp_path / 'cache'}-" + conf.split("cache-")[1][:16]]
    assert [x.text for x in root.iter("dir")] == ["WINDOWSFONTDIR"] and len(list(root.iter("match"))) == 15
    # a variable font's typographic family is no DirectWrite family (a Windows 11 PC has neither
    # "Sitka" nor "Segoe UI Variable"); Bahnschrift's instances add weight and width words only: it keeps its own
    edits = re.findall(r'<test name="(\w+)"><string>([^<]+)</string></test><test name="namedinstance"><bool>(\w+)'
                       r'</bool></test><edit name="\1" mode="(\w+)"(?:><string>([^<]+)<)?', rules)  # fmt: skip
    assert edits == [("family", "Sitka", "true", "delete", ""), ("family", "Sitka", "false", "delete", ""),
                     ("fullname", "Sitka", "true", "delete", ""), ("fullname", "Sitka", "false", "delete", ""),
                     ("family", "Segoe UI Variable", "true", "delete", ""),
                     ("family", "Segoe UI Variable", "false", "assign", "Segoe UI Variable Text"),
                     ("fullname", "Segoe UI Variable", "true", "delete", ""),
                     ("fullname", "Segoe UI Variable", "false", "assign", "Segoe UI Variable Text")]  # fmt: skip
    # the font's own default and variable faces keep a family (its default instance's): Segoe UI
    # Variable's had none left, which fontconfig's matcher took for "Comic Sans MS" and 53 more families
    assert emulation.windows_default_families(fc_list) == {
        r"C:\Windows\fonts\SitkaVF.ttf": ("Sitka Text", True),
        r"C:\Windows\fonts\SegUIVar.ttf": ("Segoe UI Variable Text", False),
    }
    # an Italic file's default instance is the regular-weight italic one (SitkaVF-Italic's "Sitka Text")
    italic = [r"C:\Windows\fonts\SitkaVF-Italic.ttf|Sitka,Sitka Text|Text Italic," + s for s in (
        "Small Italic|True", "Text Bold Italic|True", "Banner Italic|True", "Italic|False")]  # fmt: skip
    assert emulation.windows_default_families("\n".join(italic)) == {
        r"C:\Windows\fonts\SitkaVF-Italic.ttf": ("Sitka Text", True)}
    # two sizes without a regular instance: no default family is guessed, the faces keep the typographic one
    two = [r"C:\Windows\fonts\SegUIVar.ttf|Segoe UI Variable|Regular," + s for s in ("Semibold Display|True",
                                                                                     "Bold Small|True")]  # fmt: skip
    assert "<bool>false</bool>" not in emulation.windows_instance_rules("\n".join(two))
    assert emulation.windows_instance_rules(fc_list.splitlines()[5]) == ""
    shared = str(tmp_path / "WindowsApps" / "Microsoft.WindowsTerminal")  # its Cascadia Code, as DirectWrite lists it
    more = ET.fromstring(emulation.windows_host_fontconfig(system, tmp_path / "cache", rules, [shared]))
    assert [x.text for x in more.iter("dir")] == ["WINDOWSFONTDIR", shared]


@pytest.mark.skipif(not shutil.which("fc-list"), reason="needs fontconfig")
def test_a_closed_windows_set_finds_a_named_instance_only_when_it_lists_it(tmp_path):
    """A Windows device's closed set (emulation.fontconfig_scan) with windows_instance_rules before its own scan rules:
    a named instance's DirectWrite family ("Sitka Small", here added to an installed face) is a family where the
    device's list has it and none where it does not; the inventory that picks substitutes sees it too."""
    from xml.sax.saxutils import escape

    out = subprocess.run(["fc-list", "--format", "%{file}|%{family[0]}|%{style[0]}\n"], capture_output=True,
                         text=True).stdout  # fmt: skip
    face = next((x.split("|") for x in out.splitlines()
                 if x.count("|") == 2 and x.startswith(tuple(emulation.SYSTEM_FONT_DIRS))), None)  # fmt: skip
    if face is None:
        pytest.skip("no installed face")
    file, family, style = face
    rules = (f'  <match target="scan"><test name="file"><string>{escape(file)}</string></test>'
             f'<test name="style"><string>{escape(style)}</string></test>'
             '<edit name="family" mode="append_last"><string>Lds Instance Small</string></edit></match>\n')  # fmt: skip

    def names(listed: list[str] | None) -> set[str]:
        conf = tmp_path / f"{len(listed or [])}.conf"
        conf.write_text(emulation.fontconfig_conf(listed, None, cache=tmp_path / "cache", scan_rules=rules))
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "FONTCONFIG_FILE": str(conf)}
        got = subprocess.run(["fc-list", "--format", "%{file}|%{style[0]}|%{family}\n"], capture_output=True,
                             text=True, env=env).stdout  # fmt: skip
        return {n for x in got.splitlines() if x.startswith(f"{file}|{style}|") for n in x.split("|")[2].split(",")}

    assert names([family, "Lds Instance Small"]) == {family, "Lds Instance Small"}
    assert names([family]) == {family}
    assert "Lds Instance Small" in names(None)


MAC_CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 "
    "Safari/537.36"
)


def test_a_macs_text_rows_are_plausible_and_name_what_coretext_does_here():
    """A Chrome Mac's render.text_metrics and canvas_text apply patch 0033 but CoreText does not run here: a
    differing value is INFO with the cause (its rasteriser, PingFang's hvgl outlines), an equal one APPLIED."""
    from lds.devicelab.resolve import font_plausible, pingfang_drawn
    from tests.unit.test_device_accuracy import host as accuracy_host
    from tests.unit.test_device_accuracy import profile, rows_of, session_doc
    from tests.unit.test_device_accuracy import snap as accuracy_snap

    doc = accuracy_snap("macos_safari_m1", platform__user_agent=MAC_CHROME_UA, platform__vendor="Google Inc.",
                        browser__family="chrome", browser__engine="blink", browser__version="157.0.8103.78",
                        render__emoji_metrics={"\U0001f603": {"canvas": [32, 1, 34, 30, 5, 30, 7], "dom": [32, 42]}},
                        render__dom_rects={"boxes": [], "text": {"serif": {"element": [10, 400, 218.9453125, 22.5]}}})  # fmt: skip
    r = resolve(profile(), {"s1": doc}, accuracy_host(features=("font_platform",)))
    for p in ("render.text_metrics", "render.canvas_text", "render.emoji_metrics", "render.dom_rects"):
        row = rows_of(r)[p]
        assert (row.plan, row.accuracy) == ("APPLY", "plausible"), p
        assert row.reason.startswith(APPLIED_REASON["font_platform"]) and "hvgl" in row.reason, p
        assert "falls to the set's font for the script" in row.reason, p  # no patch 0099: fontconfig's Han
        assert "fall to fontconfig's font for the script where CoreText" in row.reason, p  # no patch 0111
    cascade = resolve(profile(), {"s1": doc}, accuracy_host(features=("font_platform", "han_cascade")))
    assert "Songti SC stands in" in rows_of(cascade)["render.dom_rects"].reason  # F3: the line box of CoreText's Han
    lists = resolve(profile(), {"s1": doc}, accuracy_host(features=("font_platform", "han_cascade", "coretext_cascade")))
    assert "CoreText's cascade list of the primary font's class (patch 0111" in rows_of(lists)["render.dom_rects"].reason
    # a macOS host whose build's fontconfig lists PingFang (mac-0100: CoreText draws its hvgl faces) keeps PingFang SC
    # itself, no alias, and says so; its fonts.conf without PingFang's directory (an older build) keeps the alias
    families = ["Helvetica", "Times", "PingFang SC", "Songti SC", "Heiti SC"]
    mac = dataclasses.replace(accuracy_host(features=("font_platform", "han_cascade", "coretext_hvgl")),
                              host_os="macos", chromium_fontconfig=True, font_families=set(families))  # fmt: skip
    own = resolve(profile(), {"s1": session_doc(doc, fonts__families=families)}, mac)
    assert "PingFang SC" in own.env.fonts.families and "PingFang SC" not in own.env.fonts.aliases
    why = rows_of(own)["render.dom_rects"].reason
    assert "by CoreText on a macOS host (patch mac-0100)" in why and "Songti SC stands in" not in why
    old = resolve(profile(), {"s1": session_doc(doc, fonts__families=families)},
                  dataclasses.replace(mac, font_families=set(families) - {"PingFang SC"}))  # fmt: skip
    assert old.env.fonts.aliases.get("PingFang SC") == "Heiti SC"
    assert "is not drawn here" in rows_of(old)["render.dom_rects"].reason
    # a Linux or Windows host whose library has the user's PingFangUI.ttc and whose build reads hvgl (0128)
    assert pingfang_drawn(own.env.fonts, {"hvgl_outlines"}) and not pingfang_drawn(old.env.fonts, {"hvgl_outlines"})
    assert "LDS's hvgl reader fitted to CoreText (patch 0128)" in font_plausible("mac", {"hvgl_outlines"}, True)
    # 0129: with coretext_pingfang_ui Han after the system font is .PingFang UI SC's own face
    ui = font_plausible("mac", {"hvgl_outlines", "han_cascade", "coretext_pingfang_ui"}, True)
    assert ".PingFang UI SC's Text or Display face" in ui and "Heiti SC standing in" not in ui
    assert "Heiti SC standing in" in font_plausible("mac", {"hvgl_outlines", "han_cascade"}, True)
    metrics = doc.value("render", "text_metrics")
    wider = {**metrics, "sans-serif": [metrics["sans-serif"][0] - 0.32, *metrics["sans-serif"][1:]]}
    seen = session_doc(doc, render__text_metrics=wider, render__canvas_text="0" * 64)
    rep = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    for p in ("render.text_metrics", "render.canvas_text"):
        assert rep[p]["result"] == "INFO" and "differs, as a plausible" in rep[p]["reason"], rep[p]
        assert "PingFang" in rep[p]["reason"] and "rasteriser" in rep[p]["reason"], p
    rep = {x["parameter"]: x for x in build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["render.text_metrics"]["result"] == "APPLIED" and rep["render.canvas_text"]["result"] == "APPLIED"
    assert rep["render.emoji_metrics"]["result"] == "APPLIED"  # patch 0033's CoreText emoji rules, not OWN
    win = resolve(profile(), {"s1": snap("windows_chrome_nvidia")}, accuracy_host(features=("font_platform",)))
    assert rows_of(win)["render.emoji_metrics"].plan != "APPLY"  # CoreText's rules are a Mac's only


def test_android_3d_emoji_selects_only_the_measured_fallback():
    from lds.devicelab import fonts, open_fonts
    from lds.devicelab.resolve import AOSP_TEXT_SCRIPTS, MISSING_ANDROID_EMOJI_3D
    from lds.devicelab.sessions import with_fonts

    name = fonts.ANDROID_EMOJI_3D
    pin = next(f for f in open_fonts.selected(["emoji-3d"]) if f["name"] == name)
    stock = android_fonts.resolve(14, CATALOG)
    alt = Path("/lib") / name
    changed = android_fonts.resolve(14, CATALOG, emoji_3d=alt)
    original = ("/lib/NotoColorEmoji.ttf", 0)
    expected = dict(stock.faces)
    expected[str(alt), 0] = expected.pop(original)
    assert changed.faces == expected and changed.chain == stock.chain
    assert changed.local[str(alt), 0] == stock.local[original]
    assert changed.missing == stock.missing

    profile = LabProfileCreate(name="p", source_snapshot_id="s1")
    boxes = {s: {"canvas": [40, 0, 38, 30, 8, 30, 8]} for s in ("😃", "☺️", "❤️", "🇪🇺")}
    scripts = {f: [*runs, 20] for f, runs in AOSP_TEXT_SCRIPTS.items()}

    def plan(emoji, widths, installed=True):
        doc = json.loads((FIXTURES / "android_chrome.json").read_text())
        for key, data in (("emoji_metrics", emoji), ("text_scripts", widths)):
            doc["observations"].append({"category": "render", "name": key, "value": data, "status": "available",
                                        "source": "", "method": "measurement", "note": ""})  # fmt: skip
        h = host(("font_platform",), android_fonts={14: stock}, font_hashes={pin["sha256"]: name} if installed else {})
        return resolve(profile, {"s1": DeviceSnapshotDoc.model_validate(doc)}, h)

    matched = plan(boxes, scripts)
    assert matched.env.fonts.android_emoji_3d
    missing = plan(boxes, scripts, installed=False)
    assert not missing.env.fonts.android_emoji_3d
    refreshed = {r["parameter"]: r for r in with_fonts(missing.to_dict(), matched)["rows"]}
    text = {"render.text_metrics", "render.text_scripts"}
    assert {p for p, r in rows(missing).items() if r.reason == MISSING_ANDROID_EMOJI_3D} == text
    for p in text:
        assert rows(missing)[p].plan == "UNSUPPORTED"
        assert rows(matched)[p].plan == refreshed[p]["plan"] == "APPLY"
    for other, widths in (
        ({"😃": boxes["😃"]}, scripts),
        ({**boxes, "❤️": {"canvas": [39.84375, -2, 37, 28, 6, 30, 8]}}, scripts),
        ({**boxes, "😃": {"canvas": [40, 0, 38, 31, 8, 30, 8]}}, scripts),
        (boxes, {f: [*runs, 19.921875] for f, runs in AOSP_TEXT_SCRIPTS.items()}),
    ):
        assert not plan(other, widths).env.fonts.android_emoji_3d
        assert all(rows(plan(other, widths, installed=False))[p].plan == "APPLY" for p in text)


def test_an_android_capture_whose_fonts_are_not_aosp_leaves_text_metrics_unsupported():
    """OEM Android fonts are not in the open library: the AOSP widths this host draws are not the device's."""
    from lds.devicelab.resolve import AOSP_TEXT_SCRIPTS, AOSP_TEXT_WIDTH, OEM_ANDROID_TEXT

    aosp = {f: [w, 14, 3, -1, w] for f, w in AOSP_TEXT_WIDTH.items()}
    scripts = {f: [*runs, 19.921875] for f, runs in AOSP_TEXT_SCRIPTS.items()}
    host_fp = host(("font_platform",), android_fonts={14: android_fonts.resolve(14, CATALOG)})
    same = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"),
                   {"s1": snap("android_chrome", render__text_metrics=aosp)}, host_fp)  # fmt: skip
    assert rows(same)["render.text_metrics"].plan == "APPLY"
    oem = {**aosp, "sans-serif": [235.94534301757812, 14, 3, -1, 235.02346801757812],
           "system-ui": [235.94534301757812, 14, 3, -1, 235.02346801757812],
           "cursive": [208.3354034423828, 14, 5, 0, 207.4135284423828]}  # fmt: skip
    by = rows(resolve(LabProfileCreate(name="p", source_snapshot_id="s1"),
                      {"s1": snap("android_chrome", render__text_metrics=oem)}, host_fp))  # fmt: skip
    assert (by["render.text_metrics"].plan, by["render.text_metrics"].reason) == ("UNSUPPORTED", OEM_ANDROID_TEXT)
    assert by["fonts.platform"].plan == "APPLY"
    # Script runs: Latin/digits/Cyrillic of sans-serif, and cursive's Cyrillic fallback.
    oem_scripts = {**scripts, "sans-serif": [122.2265625, 35.625, 26.484375, 16.000030517578125, 19.921875],
                   "cursive": [95.96817016601562, 33.02406311035156, 26.78125, 16.000030517578125, 19.921875]}
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    doc["observations"] += [{"category": "render", "name": "text_scripts", "value": oem_scripts, "status": "available",
                             "source": "", "method": "measurement", "note": ""}]  # fmt: skip
    by = rows(resolve(LabProfileCreate(name="p", source_snapshot_id="s1"),
                      {"s1": DeviceSnapshotDoc.model_validate(doc)}, host_fp))  # fmt: skip
    assert (by["render.text_scripts"].plan, by["render.text_scripts"].reason) == ("UNSUPPORTED", OEM_ANDROID_TEXT)
    # The same emoji-advance shift on every family is still the AOSP Latin fonts.
    shifted = {f: [w + 0.078125, 15, 4, -1, w] for f, w in AOSP_TEXT_WIDTH.items()}
    by = rows(resolve(LabProfileCreate(name="p", source_snapshot_id="s1"),
                      {"s1": snap("android_chrome", render__text_metrics=shifted)}, host_fp))  # fmt: skip
    assert by["render.text_metrics"].plan == "APPLY"


def test_an_identity_of_this_hosts_os_resolves_against_this_hosts_fonts(monkeypatch):
    """A Windows identity without a font set on a Windows host (Windows Server: Gulim's GulimChe, no Meiryo nor Yu Mincho)
    takes Chrome's list members and standard families from the host's fonts, as Chrome for Testing there."""
    from lds.services import font_presets

    monkeypatch.setattr(font_presets, "HOST_OS", "windows")
    monkeypatch.setattr(emulation, "host_families", lambda: frozenset({"Yu Gothic", "MS Gothic", "Gulim", "Arial"}))
    win = env(client_hints={"platform": "Windows", "platform_version": "15.0.0"})
    ja, ko = (env(**win.model_dump(exclude_unset=True), languages=[t]) for t in ("ja-JP", "ko-KR"))
    fonts = lambda e: emulation.profile_prefs(e, "allow")["webkit"]["webprefs"]["fonts"]  # noqa: E731
    assert (fonts(ja)["standard"]["Zyyy"], fonts(ja)["serif"]["Zyyy"]) == ("Yu Gothic", "Yu Gothic")
    assert fonts(ko)["fixed"]["Zyyy"] == "Gulimche"  # GulimChe: the other name of Gulim's file
