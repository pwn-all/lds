"""Text as on the device's OS (patch 0033, --lds-font-platform, feature font_platform) and Android's fonts.xml as the
profile's fontconfig (lds.runtime.browser.android_fonts), in the LDS Chromium build.

- android: Chrome on Android's FreeType parameters for every font, whatever this host's fontconfig says: a fontconfig
  that turns hinting full and antialiasing off changes this host's own text, not the Android text.
- mac, win: their metric rules: the x-height (CSS ex) macOS measures from the glyph, the character widths an
  <input size> takes (Windows: the font's maximum advance; macOS: the ascent), and macOS's 15% ascent for Times.
- fonts.xml: pages see its names and aliases and no font's own family name; a family of this host outside the set
  draws exactly as the generic fallback (width and pixels, in Latin, Arabic, Devanagari, CJK and in a worker), and
  local() finds neither its full nor its PostScript name (the absence tests below).

Needs a build installed by native/chromium/build.sh (LDS_NATIVE_CHROME selects it) and this host's DejaVu,
Liberation and Noto fonts (fonts-dejavu-core, fonts-liberation, fonts-noto-core, fonts-noto-color-emoji).
"""

import base64
import json
import os
import shutil
from pathlib import Path

import pytest

from tests.integration.test_native_switches import FEATURES, evaluate, needs, port  # noqa: F401 (fixture)
from tests.support.sfnt import renamed

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

# fonts-liberation; elsewhere (Windows) LDS_LIBERATION_DIR names a copy of its files
LIBERATION = Path(os.environ.get("LDS_LIBERATION_DIR") or "/usr/share/fonts/truetype/liberation")
TEXT = """(() => {
  const c = document.createElement('canvas'); c.width = 320; c.height = 64;
  const g = c.getContext('2d', {willReadFrequently: true});
  g.font = '15px sans-serif'; g.fillText('Cwm fjordbank glyphs vext quiz', 2, 20);
  g.font = 'italic 13px serif'; g.fillText('Hamburgefonstiv 0123', 2, 48);
  const px = g.getImageData(0, 0, 320, 64).data;
  let h = 2166136261;
  for (const v of px) h = Math.imul(h ^ v, 16777619) >>> 0;
  return h;
})()"""
METRICS = """(() => {
  const box = (css, html) => {
    const e = document.createElement('div'); e.style.cssText = 'position:absolute;' + css; e.innerHTML = html;
    document.body.appendChild(e); return e.getBoundingClientRect();
  };
  const input = document.createElement('input'); input.size = 10; input.style.font = '13px "Liberation Sans"';
  input.style.padding = '0'; input.style.border = '0'; document.body.appendChild(input);
  return {
    ex: box('width:10ex;font:16px "Liberation Sans"', '').width,
    input: input.getBoundingClientRect().width,
    times: box('font:32px Times;line-height:normal', 'Hx').height,
    x: (() => { const g = document.createElement('canvas').getContext('2d'); g.font = '16px "Liberation Sans"';
                return g.measureText('x').actualBoundingBoxAscent; })(),
  };
})()"""
WITH_TIMES = """<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd"><fontconfig>
  <dir>{dir}</dir><cachedir>{cache}</cachedir>
  {extra}
</fontconfig>"""
HOST_SETTINGS = """<match target="font"><edit name="antialias" mode="assign"><bool>false</bool></edit>
  <edit name="hintstyle" mode="assign"><const>hintfull</const></edit><edit name="autohint" mode="assign"><bool>false</bool></edit>
  <edit name="hinting" mode="assign"><bool>true</bool></edit></match>"""


def _liberation(tmp: Path, extra: str = "") -> dict[str, str]:
    """A closed fontconfig: Liberation's regular faces and a copy of Liberation Serif that names itself Times."""
    if not (LIBERATION / "LiberationSerif-Regular.ttf").is_file():
        pytest.skip("needs fonts-liberation")
    fonts = tmp / "fonts"
    if not fonts.is_dir():
        fonts.mkdir()
        for f in LIBERATION.glob("Liberation*-Regular.ttf"):
            (fonts / f.name).symlink_to(f)
        (fonts / "Times.ttf").write_bytes(renamed((LIBERATION / "LiberationSerif-Regular.ttf").read_bytes(), "Times"))
    conf = tmp / f"fonts{len(extra)}.conf"
    conf.write_text(WITH_TIMES.format(dir=fonts, cache=tmp / "cache", extra=extra))
    return {"FONTCONFIG_FILE": str(conf)}


async def test_android_text_ignores_this_hosts_fontconfig_settings(port, tmp_path):  # noqa: F811
    needs("font_platform")
    plain, settings = _liberation(tmp_path), _liberation(tmp_path, HOST_SETTINGS)
    host = await evaluate(port, TEXT, env=plain)
    assert await evaluate(port, TEXT, env=settings) != host  # this host's own text follows its fontconfig
    android = await evaluate(port, TEXT, "--lds-font-platform=android", env=plain)
    assert android != host
    assert await evaluate(port, TEXT, "--lds-font-platform=android", env=settings) == android
    mac = await evaluate(port, TEXT, "--lds-font-platform=mac", env=plain)
    win = await evaluate(port, TEXT, "--lds-font-platform=win", env=plain)
    assert len({host, android, mac, win}) == 4
    assert await evaluate(port, TEXT, "--lds-font-platform=mac", env=settings) == mac


async def test_mac_and_windows_metric_rules(port, tmp_path):  # noqa: F811
    needs("font_platform")
    env = _liberation(tmp_path)
    linux = await evaluate(port, METRICS, env=env)
    android = await evaluate(port, METRICS, "--lds-font-platform=android", env=env)
    mac = await evaluate(port, METRICS, "--lds-font-platform=mac", env=env)
    win = await evaluate(port, METRICS, "--lds-font-platform=win", env=env)
    assert android == linux  # Android's metric rules are Linux's (font_metrics.cc, simple_font_data.cc)
    # the x-height from the x glyph's outline box (as Blink on macOS takes it), the OS/2 table's on Linux and Windows
    assert mac["ex"] == 10 * mac["x"] and not mac["x"].is_integer() and win["ex"] == linux["ex"]
    assert len({linux["input"], mac["input"], win["input"]}) == 3  # three character width rules
    assert mac["times"] > win["times"] == linux["times"]  # 15% more ascent for Times, Helvetica, Courier


BOXES = r"""(() => {
  const c = document.createElement('canvas').getContext('2d');
  const m = (font, text) => { c.font = font; const x = c.measureText(text);
    return [x.width, x.actualBoundingBoxAscent, x.actualBoundingBoxDescent, x.actualBoundingBoxLeft,
            x.actualBoundingBoxRight]; };
  return {regular: m('16px "Liberation Sans"', 'Hg'), thin: m('16px "Thin Sans"', 'Hg'),
          emoji16: m('16px "Apple Color Emoji"', '\u{1F603}'), emoji24: m('24px "Apple Color Emoji"', '\u{1F603}'),
          emoji256: m('256px "Apple Color Emoji"', '\u{1F603}'), emoji300: m('300.5px "Apple Color Emoji"', '\u{1F603}')};
})()"""
# Chrome for Testing 158 on macOS 27.2: measureText('😃') of Apple Color Emoji at 16 and 24 px; Google Chrome
# 158 there: at 256 px CoreText's own, beyond it Skia's 64 px advance and box (64, 58, 9, 1, 66) times s / 64
MAC_EMOJI = {"emoji16": [20, 17, 5, 1, 21], "emoji24": [24, 23, 4, 1, 26], "emoji256": [256, 226, 33, 1, 258],
             "emoji300": [300.5, 272.328125, 42.2578125, 4.6953125, 309.890625]}


async def test_mac_glyph_boxes_emoji_box_and_synthetic_bold(port, tmp_path):  # noqa: F811
    """With --lds-font-platform=mac a glyph's box is its outline's (fractional, as Blink on macOS takes it),
    a face of OS/2 weight 0 is not emboldened at 400 (macOS: only above 500; Linux: 200 above the face's weight) and,
    where LDS_APPLE_COLOR_EMOJI names the Mac's Apple Color Emoji.ttc, an emoji's box is CoreText's."""
    needs("font_platform")
    env = _liberation(tmp_path)
    fonts = tmp_path / "fonts"
    regular = (LIBERATION / "LiberationSans-Regular.ttf").read_bytes()
    (fonts / "ThinSans.ttf").write_bytes(renamed(regular, "Thin Sans", weight=0))
    emoji = os.environ.get("LDS_APPLE_COLOR_EMOJI")
    if emoji:
        (fonts / "Apple Color Emoji.ttc").symlink_to(emoji)
    linux = await evaluate(port, BOXES, env=env)
    mac = await evaluate(port, BOXES, "--lds-font-platform=mac", env=env)
    assert all(float(v).is_integer() for v in linux["regular"][1:]), linux  # FreeType's whole-pixel boxes
    assert not all(float(v).is_integer() for v in mac["regular"][1:]), mac
    assert all(abs(a - b) <= 1 for a, b in zip(mac["regular"][1:], linux["regular"][1:], strict=True))
    assert mac["thin"] == mac["regular"] and linux["thin"] != linux["regular"]  # Linux's rule emboldens weight 0
    if emoji:
        assert {k: mac[k] for k in MAC_EMOJI} == MAC_EMOJI, mac


# Android 16's fonts.xml over a library with a stand-in Roboto (Liberation Sans named Roboto-Regular.ttf) and this
# host's Noto files of the fonts.xml names; DejaVu, Liberation Serif and Noto Sans are this host's, outside the set.
ABSENT = ("DejaVu Sans", "Liberation Serif", "Noto Sans")
POSTSCRIPT = {"DejaVu Sans": "DejaVuSans", "Liberation Serif": "LiberationSerif", "Noto Sans": "NotoSans-Regular"}
SAMPLES = ("Hamburgefonstiv 0123", "مرحبا بالعالم", "नमस्ते दुनिया", "漢字かな한글")
ABSENCE = """async ([absent, samples, postscript]) => {
  const hash = (font, text) => {
    const c = document.createElement('canvas'); c.width = 400; c.height = 48;
    const g = c.getContext('2d', {willReadFrequently: true}); g.font = font; g.fillText(text, 2, 32);
    let h = 2166136261; for (const v of g.getImageData(0, 0, 400, 48).data) h = Math.imul(h ^ v, 16777619) >>> 0;
    return [g.measureText(text).width, h];
  };
  const local = async (n) => { try { await new FontFace('p' + Math.random(), `local("${n}")`).load(); return true; }
                               catch { return false; } };
  const worker = new Worker(URL.createObjectURL(new Blob([`onmessage = (e) => {
    const g = new OffscreenCanvas(8, 8).getContext('2d');
    postMessage(e.data.map(([font, text]) => { g.font = font; return g.measureText(text).width; }));
  }`])));
  const jobs = absent.flatMap((f) => samples.flatMap((t) => [[`32px "${f}", monospace`, t], ['32px monospace', t]]));
  const inWorker = await new Promise((r) => { worker.onmessage = (e) => r(e.data); worker.postMessage(jobs); });
  const out = {};
  for (const f of absent) {
    out[f] = {
      same: samples.map((t) => JSON.stringify(hash(`32px "${f}", monospace`, t)) === JSON.stringify(hash('32px monospace', t))),
      local: await local(f), postscript: await local(postscript[f]),
    };
  }
  out.worker = jobs.map((_, i) => i % 2 ? null : inWorker[i] === inWorker[i + 1]).filter((x) => x !== null);
  out.arial = hash('32px arial', samples[0])[1] === hash('32px "sans-serif"', samples[0])[1];
  out.own_name = hash('32px "Liberation Sans", monospace', samples[0])[1] === hash('32px monospace', samples[0])[1];
  out.roboto_local = await local('Liberation Sans');  // the stand-in's own full name: local() still finds it
  out.serif = hash('32px serif', samples[0])[1] !== hash('32px sans-serif', samples[0])[1];
  return out;
}"""


def _android_conf(tmp: Path) -> tuple[dict[str, str], object]:
    from lds.runtime.browser import android_fonts

    if not (LIBERATION / "LiberationSans-Regular.ttf").is_file() or not shutil.which("fc-query"):
        pytest.skip("needs fonts-liberation and fontconfig")
    lib = tmp / "library"
    lib.mkdir()
    shutil.copy(LIBERATION / "LiberationSans-Regular.ttf", lib / "Roboto-Regular.ttf")
    af = android_fonts.resolve(16, android_fonts.catalog(16, lib))
    if "serif" not in af.names:
        pytest.skip("needs this host's NotoSerif-Regular.ttf (fonts-noto-core)")
    conf = tmp / "fontconfig" / "fonts.conf"
    conf.parent.mkdir()
    conf.write_text(android_fonts.fontconfig(af, conf.parent))
    return {"FONTCONFIG_FILE": str(conf)}, af


async def test_android_fonts_xml_names_and_absence_of_this_hosts_fonts(port, tmp_path):  # noqa: F811
    needs("font_platform")
    env, af = _android_conf(tmp_path)
    assert "arial" in af.aliases and "sans-serif" in af.names  # type: ignore[attr-defined]
    arg = json.dumps([list(ABSENT), list(SAMPLES), POSTSCRIPT])
    seen = await evaluate(port, f"({ABSENCE})({arg})", "--lds-font-platform=android", env=env)
    for family in ABSENT:
        assert seen[family] == {"same": [True] * len(SAMPLES), "local": False, "postscript": False}, family
    assert all(seen["worker"]), seen["worker"]
    assert seen["arial"] is True  # fonts.xml: arial -> sans-serif
    assert seen["own_name"] is True  # a font's own family name does not match, as on Android
    assert seen["roboto_local"] is True and seen["serif"] is True


async def test_metric_family_substitutions_follow_the_profile_platform(port, tmp_path):  # noqa: F811
    needs("metric_compat_gate")
    regular = LIBERATION / "LiberationSans-Regular.ttf"
    mono = LIBERATION / "LiberationMono-Regular.ttf"
    if not (regular.is_file() and mono.is_file()):
        pytest.skip("needs fonts-liberation")
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / regular.name).symlink_to(regular)
    conf = tmp_path / "fonts.conf"
    conf.write_text(WITH_TIMES.format(dir=fonts, cache=tmp_path / "cache", extra=""))
    env = {"FONTCONFIG_FILE": str(conf)}
    uri = "data:font/ttf;base64," + base64.b64encode(mono.read_bytes()).decode()
    measure = """async (uri) => {
      const fallback = await new FontFace('FixtureMono', `url(${uri})`).load();
      document.fonts.add(fallback);
      const ctx = document.createElement('canvas').getContext('2d');
      return ['Arial, FixtureMono', '"Liberation Sans"', 'FixtureMono'].map((family) => {
        ctx.font = '24px ' + family;
        return ctx.measureText('WWWWWWWW').width;
      });
    }"""
    expression = f"({measure})({json.dumps(uri)})"
    requested, sans, mono = await evaluate(port, expression, env=env)
    assert requested == sans and sans != mono
    for platform in ("mac", "win"):
        requested, sans, mono = await evaluate(port, expression, f"--lds-font-platform={platform}", env=env)
        assert requested == mono and sans != mono


async def test_a_mac_without_times_does_not_find_times_new_roman_by_that_name(port, tmp_path):  # noqa: F811
    from lds.runtime.browser.emulation import fontconfig_conf

    needs("coretext_times")
    if not all((LIBERATION / f"Liberation{f}-Regular.ttf").is_file() for f in ("Serif", "Mono")):
        pytest.skip("needs fonts-liberation")
    aliases = {"Times New Roman": "Liberation Serif"}
    names = ["Times New Roman", "Liberation Mono"]
    conf = tmp_path / "fonts.conf"
    conf.write_text(fontconfig_conf(names, LIBERATION, aliases, cache=tmp_path / "cache", library_only=True,
                                    script_fallback=True))
    measure = """(() => {
      const ctx = document.createElement('canvas').getContext('2d');
      return ['Times', 'Times New Roman', 'Liberation Mono'].map(name => {
        ctx.font = '24px "' + name + '", "Liberation Mono"';
        return ctx.measureText('WWWWWWWW').width;
      });
    })()"""
    times, roman, mono = await evaluate(port, measure, "--lds-font-platform=mac", env={"FONTCONFIG_FILE": str(conf)})
    assert times == mono != roman


async def test_a_substitute_is_not_found_under_its_own_name(port, tmp_path):  # noqa: F811
    """A device family rendered with a substitute (the profile's alias Arial -> Liberation Sans) while the substitute
    itself, asked for by name, is absent (emulation.fontconfig_hidden; Skia's own-name match, patch 0037)."""
    needs("hidden_substitutes")
    from lds.runtime.browser.emulation import fontconfig_hidden

    regular, mono = LIBERATION / "LiberationSans-Regular.ttf", LIBERATION / "LiberationMono-Regular.ttf"
    if not (regular.is_file() and mono.is_file()):
        pytest.skip("needs fonts-liberation")
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / regular.name).symlink_to(regular)
    alias = "<alias><family>Arial</family><prefer><family>Liberation Sans</family></prefer></alias>"
    extra = fontconfig_hidden(["Arial"], {"Arial": "Liberation Sans"}) + alias
    conf = tmp_path / "fonts.conf"
    conf.write_text(WITH_TIMES.format(dir=fonts, cache=tmp_path / "cache", extra=extra))
    uri = "data:font/ttf;base64," + base64.b64encode(mono.read_bytes()).decode()
    measure = """async (uri) => {
      document.fonts.add(await new FontFace('FixtureMono', `url(${uri})`).load());
      const ctx = document.createElement('canvas').getContext('2d');
      return ['Arial, FixtureMono', '"Liberation Sans", FixtureMono', 'FixtureMono'].map((family) => {
        ctx.font = '24px ' + family;
        return ctx.measureText('WWWWWWWW').width;
      });
    }"""
    for flags in ((), ("--lds-font-platform=mac",)):
        arial, own_name, mono_width = await evaluate(
            port, f"({measure})({json.dumps(uri)})", *flags, env={"FONTCONFIG_FILE": str(conf)}
        )
        assert own_name == mono_width != arial, flags
    if "hidden_substitutes_listed" in FEATURES:  # local() finds no such substitute either
        local = "new FontFace('x', 'local(\"Liberation Sans\")').load().then(() => 'found', () => 'absent')"
        assert await evaluate(port, local, env={"FONTCONFIG_FILE": str(conf)}) == "absent"


LOCAL_NAMES = """(async () => {
  const local = async (n) => { try { await new FontFace('p' + Math.random(), `local("${n}")`).load(); return true; }
                               catch (e) { return false; } };
  return [await local('Liberation Sans'), await local('liberation sans'), await local('LiberationSans'),
          await local('Libera tion Sans')];
})()"""


async def test_local_names_are_exact_on_mac_and_windows(port, tmp_path):  # noqa: F811
    """Patch 0037: fontconfig's listing ignores blanks, so local("Libera tion Sans") finds Liberation
    Sans, as Chrome on Linux does; CoreText (MatchUniqueFont), DirectWrite and Android's FontTableMatcher compare the
    full and PostScript names but for case only, so a Mac, Windows or Android profile finds the exact names and not
    the blank-shifted one (Android with local_exact_android)."""
    needs("font_platform")
    env = _liberation(tmp_path)
    assert await evaluate(port, LOCAL_NAMES, env=env) == [True, True, True, True]
    for platform in ("mac", "win", *(["android"] if "local_exact_android" in FEATURES else [])):
        got = await evaluate(port, LOCAL_NAMES, f"--lds-font-platform={platform}", env=env)
        assert got == [True, True, True, False], platform


GENERIC_WIDTHS = """(() => {
  const g = document.createElement('canvas').getContext('2d');
  const w = (font, text) => { g.font = font; return g.measureText(text).width; };
  return {cursive: w('16px cursive', 'Жж'), sans: w('16px sans-serif', 'Жж'), serif: w('16px serif', 'Жж'),
          none: w('16px lds-no-such-family', 'Hamburgefonstiv'), sans_latin: w('16px sans-serif', 'Hamburgefonstiv'),
          serif_latin: w('16px serif', 'Hamburgefonstiv')};
})()"""


async def test_android_generic_families_resolve_as_chrome_on_android(port, tmp_path):  # noqa: F811
    """Patch 0127 (a Pixel 9a's cursive Жж): with --lds-font-fallback the generic families resolve as
    Chrome on Android's FontSelector does. -webkit-standard, which FontFallbackList tries after the page's families, is
    the text's own generic family: cursive's Cyrillic (a cursive face without it) falls back through the fonts.xml chain
    (here to the first named family with it, sans-serif), not into the settings' Times New Roman (serif). A family
    nothing has falls to Android's default family, sans-serif."""
    from lds.runtime.browser import android_fonts

    needs("font_fallback")
    needs("android_generic_families")
    noto = Path("/usr/share/fonts/truetype/noto")
    if not (LIBERATION / "LiberationSans-Regular.ttf").is_file() or not shutil.which("fc-query"):
        pytest.skip("needs fonts-liberation and fontconfig")
    if not (noto / "NotoSerif-Regular.ttf").is_file() or not (noto / "NotoSansArmenian-Regular.ttf").is_file():
        pytest.skip("needs fonts-noto-core (Noto Serif, Noto Sans Armenian)")
    lib = tmp_path / "library"
    lib.mkdir()
    shutil.copy(LIBERATION / "LiberationSans-Regular.ttf", lib / "Roboto-Regular.ttf")
    shutil.copy(noto / "NotoSerif-Regular.ttf", lib / "NotoSerif-Regular.ttf")
    shutil.copy(noto / "NotoSansArmenian-Regular.ttf", lib / "DancingScript-Regular.ttf")  # a cursive without Cyrillic
    af = android_fonts.resolve(16, android_fonts.catalog(16, lib, ()))
    assert {"sans-serif", "serif", "cursive"} <= set(af.names)
    conf = tmp_path / "fontconfig" / "fonts.conf"
    conf.parent.mkdir()
    conf.write_text(android_fonts.fontconfig(af, conf.parent))
    got = await evaluate(
        port, GENERIC_WIDTHS, "--lds-font-platform=android",
        f"--lds-font-fallback={android_fonts.fallback_switch(af)}", env={"FONTCONFIG_FILE": str(conf)},
    )  # fmt: skip
    assert got["sans"] != got["serif"], got
    assert got["cursive"] == got["sans"], got  # Skia's chain: no fallback family has Ж, the first named one does
    assert got["none"] == got["sans_latin"] != got["serif_latin"], got
