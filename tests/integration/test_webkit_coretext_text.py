"""WebKit patch 0084 (coretext_text): a Mac's Safari text by CoreText's rules on the real engine, against the
values Safari 27.2 measures (a MacBook Air's capture with collector 1.13.3's per-script runs, and Safari 27.2's own
engine for the rest): Cyrillic after Courier, Apple Chancery and Papyrus in CoreText's cascade faces (Menlo,
Snell Roundhand, Helvetica), Han exactly 16 px, an emoji 21 px, Times' 15% taller ascent, U+270C as text, Skia at
Safari's weight, CJK faces by the content language; stock WebKitGTK gives none of them. Needs Apple's font files: LDS_TEST_MAC_FONTS names a font library that has them."""

import json
import os
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import webkit

pytestmark = pytest.mark.usefixtures("webkit_engine")
FONTS = Path(os.environ.get("LDS_TEST_MAC_FONTS") or "/nonexistent")
FAMILIES = ["Times", "Times New Roman", "Helvetica", "Courier", "Courier New", "Menlo", "Monaco", "Apple Chancery",
            "Snell Roundhand", "Papyrus", "Lucida Grande", "Songti SC", "Apple Color Emoji", "Zapf Dingbats", "Skia",
            "Hiragino Sans", "Apple SD Gothic Neo", "Bradley Hand", "Lao MN", "Zapfino"]  # fmt: skip
SAFARI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Safari/605.1.15"
PROBE = """
  const c = document.createElement('canvas').getContext('2d'), w = (font, s) => { c.font = font; return c.measureText(s); };
  const span = document.createElement('span'); span.style.cssText = 'font:16px Times;line-height:normal';
  span.textContent = 'Hamburgefonstiv'; document.body.append(span);
  return JSON.stringify({courier: w('16px Courier', 'Жж').width, chancery: w('16px "Apple Chancery"', 'Жж').width,
    papyrus: w('16px Papyrus', 'Жж').width, han: w('16px Times', '永').width, emoji: w('16px Times', '\\u{1F603}').width,
    emoji32: [w('32px Helvetica', '\\u{1F603}').actualBoundingBoxAscent, w('32px Helvetica', '\\u{1F603}').actualBoundingBoxDescent],
    times_ascent: w('32px Times', 'x').fontBoundingBoxAscent, line: span.getBoundingClientRect().height,
    victory: w('16px Helvetica', '\\u270C').width, victoryLine: line('32px Helvetica', '\\u270C\\uFE0F'),
    skia: w('16px Skia', 'Hamburgefonstiv').width, emoji5: w('5px Helvetica', '\\u{1F603}').actualBoundingBoxRight,
    kanaKo: inLang('ko', '16px Helvetica', '\\u3042'), hanJa: inLang('ja', '16px Times', '\\u6C38'),
    lao: w('16px "Bradley Hand"', '\\u0EA5\\u0EB2\\u0EA7').width, georgian: w('16px Zapfino', '\\u10E5\\u10D0').width});
"""
PROBE = PROBE.replace("  const span", """  const line = (font, s) => { const e = document.createElement('span'); e.style.cssText = `position:absolute;font:${font};line-height:normal;white-space:nowrap`;
    e.textContent = s; document.body.append(e); return e.getBoundingClientRect().height; };
  const inLang = (lang, font, s) => { const cv = document.createElement('canvas'); cv.lang = lang; document.body.append(cv);
    const x = cv.getContext('2d'); x.font = font; return x.measureText(s).width; };
  const span""", 1)


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<!doctype html><meta charset=utf-8><title>lds</title><body>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def library_has(files: list[str]) -> bool:
    """A library copied from a Mac has its Japanese file names decomposed (NFD)."""
    names = {unicodedata.normalize("NFC", p.name) for p in FONTS.iterdir()} if FONTS.is_dir() else set()
    return names.issuperset(files)


def run(device: dict, probe: str = PROBE, families: list[str] = FAMILIES) -> dict:
    """The probe on a page of 127.0.0.1 in a session whose font set is FAMILIES from LDS_TEST_MAC_FONTS (a directory
    the WebKit sandbox can read)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # a Mac's identity: a library imported per platform (lds fonts import --platform mac) gives only a Mac its files
    env = {"user_agent": SAFARI, "platform": "MacIntel", "fonts": {"families": families, "aliases": {}, "library_only": True}}
    try:
        r = webkit.run(env, f"http://127.0.0.1:{server.server_address[1]}/", action="call_async", script=probe,
                       font_dir=FONTS, device=device, timeout_ms=60000)  # fmt: skip
    finally:
        server.shutdown()
        server.server_close()
    return json.loads(r["result"])


def test_a_macs_safari_measures_text_as_coretext_does():
    if "coretext_text" not in webkit.features():
        pytest.skip("the LDS WebKit prefix here has no coretext_text (patch 0084)")
    if not (FONTS / "Apple Color Emoji.ttc").is_file():
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Apple's fonts")
    out = run({"apple_css": "mac", "coretext": "mac"})
    assert out["courier"] == 19.265625 and out["chancery"] == pytest.approx(31.264, abs=1e-5), out  # Menlo, Snell
    assert out["papyrus"] == 28.3515625 and out["han"] == 16 and out["emoji"] == 21, out  # Helvetica; Songti; ACE
    assert out["emoji32"] == [28, 4], out  # the emoji's box lowered by 1/8 em
    assert out["times_ascent"] == 29 and out["line"] == 18, out  # Times' ascent 24 + round(32 * 0.15)
    # U+270C as text in Zapf Dingbats, its emoji's line box Helvetica's; Skia at Safari's GX weight; the
    # emoji box shifted by its trak; kana under ko in Apple SD Gothic Neo; Han under ja in Hiragino Mincho ProN (Times);
    # Lao after Bradley Hand in Lao MN Bold (weight class 400); Georgian after Zapfino in Helvetica-Oblique
    assert out["victory"] == 8.78125 and out["victoryLine"] == 37 and out["skia"] == 124.828125, out
    assert out["emoji5"] == pytest.approx(6.328125) and out["kanaKo"] == pytest.approx(13.84, abs=1e-4), out
    assert out["hanJa"] == 16 and out["lao"] == 28.2265625 and out["georgian"] == 17.6171875, out
    stock = run({"apple_css": "mac"})
    assert stock["courier"] != out["courier"] and stock["emoji"] != 21 and stock["line"] != 18, stock


# 0089: text after system-ui in CoreText's hidden faces, canvas widths and a span's line at 16 px
UI_PROBE = """
  const c = document.createElement('canvas').getContext('2d'); c.font = '16px system-ui';
  const w = (s) => c.measureText(s).width;
  const e = document.createElement('span'); e.style.cssText = 'position:absolute;font:16px system-ui;line-height:normal';
  e.textContent = '\\u0633\\u0644\\u0627\\u0645'; document.body.append(e);
  return JSON.stringify({salam: w('\\u0633\\u0644\\u0627\\u0645'), lamAlef: w('\\u0644\\u0627'), meem: w('\\u0645'),
    armenian: w('\\u0531\\u0532\\u0533\\u0534'), georgian: w('\\u10D0\\u10D1\\u10D2\\u10D3'), line: e.getBoundingClientRect().height});
"""


def test_text_after_the_system_font_is_one_font_run_per_hidden_face():
    """Safari 27.2's own engine on macOS 27.2 joins سلام after system-ui to 29.1171875 px at 16 px (the session drew
    the four isolated letters, 39.3359375), makes لا its lam-alef ligature and kerns Armenian and Georgian; .SF Arabic
    without a line gap: a line of 20 at 16 px (0089)."""
    if "coretext_shared_faces" not in webkit.features():
        pytest.skip("the LDS WebKit prefix here has no coretext_shared_faces (patch 0089)")
    if not (FONTS / "SFArabic.ttf").is_file():
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Apple's system fonts")
    sf = ["System Font", ".SF Arabic", ".SF Armenian", ".SF Georgian"]
    out = run({"apple_css": "mac", "coretext": "mac"}, UI_PROBE, sf)
    assert out == {"salam": 29.1171875, "lamAlef": 8.59375, "meem": 8.25, "armenian": 45.84375, "georgian": 37.046875,
                   "line": 20}, out  # fmt: skip


# 0091: Hebrew after a script face, Safari's simple text (WidthIterator: the text's order); Arabic stays
# CoreText's line (visual order). Canvas widths at 16 px against Safari 27.2's engine on macOS 27.2.
RTL_PROBE = """
  const c = document.createElement('canvas').getContext('2d'); c.font = '16px "Apple Chancery"';
  const w = (s) => c.measureText(s).width;
  return JSON.stringify({shalom: w('\\u05E9\\u05DC\\u05D5\\u05DD'), shal: w('\\u05E9\\u05DC\\u05D5'),
    salam: w('\\u0633\\u0644\\u0627\\u0645')});
"""


def test_simple_right_to_left_text_is_summed_in_the_texts_order():
    """Safari measures Hebrew letters without points as simple text, adding their advances in the text's order
    (שלום 36.45960998535156; the visual order HarfBuzz gives was 36.45961380004883), and Arabic on CoreText's line in
    visual order (سلام 27.674503326416016, unchanged)."""
    if "coretext_text_order" not in webkit.features():
        pytest.skip("the LDS WebKit prefix here has no coretext_text_order (patch 0091)")
    if not (FONTS / "ArialHB.ttc").is_file() or not (FONTS / "Apple Chancery.ttf").is_file():
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Apple Chancery and Arial Hebrew")
    faces = ["Apple Chancery", "Arial Hebrew", ".Arial Hebrew Desk Interface", "Geeza Pro", ".Geeza Pro Interface"]
    out = run({"apple_css": "mac", "coretext": "mac"}, RTL_PROBE, faces)
    assert out == {"shalom": 36.45960998535156, "shal": 25.556312561035156, "salam": 27.674503326416016}, out


# 0092: CoreText's arithmetic: kerning on the first glyph of a pair and added as Safari's code path adds it,
# a variable face's kerning in 16.16 font units, a gvar face's advance in 16.16 of the em, glyph boxes exact and
# rounded out to whole units, a weight-trait tie in fallback. Against Safari 27.2's engine on macOS 27.2.
PRECISION_PROBE = """
  const c = document.createElement('canvas').getContext('2d'), m = (font, s) => { c.font = font; return c.measureText(s); };
  const kana = m('16px Impact', '\\u3042\\u30A2');
  return JSON.stringify({optima: m('13px Optima', 'Hamburgefonstiv').width, typewriter: m('13px "American Typewriter"', '0123').width,
    sf: m('20px system-ui', 'Hamburgefonstiv').width, thai: m('10px system-ui', '\\u0E44\\u0E17\\u0E22').width,
    kana: [kana.width, kana.actualBoundingBoxAscent, kana.actualBoundingBoxDescent]});
"""


def test_kerning_advances_and_boxes_follow_coretexts_arithmetic():
    """Optima's 'Hamburgefonstiv' at 13 px is 95.84899139404297 (HarfBuzz's kern machine split the 'iv' pair over both
    glyphs: 95.8489990234375); American Typewriter's '0123' 31.381999969482422 (the kerning added to the float advance,
    as CTFontShapeGlyphs; to the exact one 31.382001876831055); SF's at 20 px 150.83250427246094 (its kerning in 16.16
    units; HarfBuzz's 16.16 pixels 150.83248901367188); ไทย after system-ui at 10 px in .ThonburiUI 17.089691162109375
    (its advances in 16.16 of the em, truncated; hmtx 17.08984375); kana after Impact in Hiragino Sans W8, not W9 (a
    weight-trait tie), its exact box 13.3125 and 1.28125 at 16 px (Skia's 64 px path: 13.328125, 1.296875)."""
    if "coretext_precision" not in webkit.features():
        pytest.skip("the LDS WebKit prefix here has no coretext_precision (patch 0092)")
    files = ["Optima.ttc", "AmericanTypewriter.ttc", "Impact.ttf", "ヒラギノ角ゴシック W8.ttc", "ヒラギノ角ゴシック W9.ttc",
             "SFNS.ttf", "ThonburiUI.ttc"]
    if not library_has(files):
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Optima, Impact, Hiragino Sans and the system fonts")
    faces = ["Optima", "American Typewriter", "Impact", "Hiragino Sans", "System Font", ".ThonburiUI"]
    out = run({"apple_css": "mac", "coretext": "mac"}, PRECISION_PROBE, faces)
    assert out == {"optima": 95.84899139404297, "typewriter": 31.381999969482422, "sf": 150.83250427246094,
                   "thai": 17.089691162109375, "kana": [32, 13.3125, 1.28125]}, out  # fmt: skip


# 0093: line boxes of CoreText's metrics, simple text's boxes of its cmap glyphs, WidthIterator's sum
METRICS_PROBE = """
  const c = document.createElement('canvas').getContext('2d'), m = (font, s) => { c.font = font; return c.measureText(s); };
  const range = (font, s) => {
    const e = document.createElement('span');
    e.style.cssText = `position:absolute;left:0;top:0;white-space:nowrap;line-height:normal;font:${font}`;
    e.textContent = s; document.body.append(e);
    const r = e.getBoundingClientRect(), g = document.createRange(); g.selectNodeContents(e);
    const q = g.getBoundingClientRect(); e.remove(); return [q.y - r.y, q.height];
  };
  const zero = m('48px Didot', '0'), t = 'Hamburgefonstiv 0123';
  return JSON.stringify({optima: range('32px Optima', 'Hamburgefonstiv'), hiragino: range('16px "Hiragino Sans"', 'Hamburgefonstiv'),
    didot: [zero.actualBoundingBoxAscent, zero.actualBoundingBoxDescent], zapfino: m('48px Zapfino', 'g').actualBoundingBoxRight,
    ha: m('700 48px Skia', 'Ha').width, kefa: [m('italic 16px "Kefa III"', t).width, m('16px "Kefa III"', t).width],
    skia800: m('800 2048px Skia', 'H').width});
"""


def test_line_boxes_and_simple_texts_boxes_follow_coretext_and_width_iterator():
    """Safari 27.2's engine on macOS 27.2: Optima's line box at 32 px 37.984375 high, 0.5078125 below the span's top
    (CoreText's 16.16 em fractions; 1/4096 px gave 37.98388671875); Hiragino Sans' (CFF) at 16 px 17.080028533935547;
    Didot's '0' at 48 px boxed as its cmap's oldstyle figure (21.203125, 0.609375; the lining one shaping draws 34.890625,
    0.671875); Zapfino's 'g' at 48 px 34.79999923706055 to the right (its off-curve points, CoreText's CGRect); Skia at
    700, 48 px 'Ha' 66.29948425292969 (WidthIterator's sum: synthetic bold last; 66.29947662353516 before); Kefa III italic as wide as upright;
    Skia at 800 without synthetic bold ('H' 1626 units: CoreText's bold bit of a GX instance)."""
    if "coretext_metrics" not in webkit.features():
        pytest.skip("the LDS WebKit prefix here has no coretext_metrics (patch 0093)")
    files = ["Optima.ttc", "ヒラギノ角ゴシック W3.ttc", "Didot.ttc", "Zapfino.ttf", "Skia.ttf", "KefaIII.ttf"]
    if not library_has(files):
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Optima, Hiragino Sans, Didot, Zapfino, Skia, Kefa")
    faces = ["Optima", "Hiragino Sans", "Didot", "Zapfino", "Skia", "Kefa III"]
    out = run({"apple_css": "mac", "coretext": "mac", "raster": "apple"}, METRICS_PROBE, faces)
    assert out == {"optima": [0.5078125, 37.984375], "hiragino": [3.4599857330322266, 17.080028533935547],
                   "didot": [21.203125, 0.609375], "zapfino": 34.79999923706055, "ha": 66.29948425292969,
                   "kefa": [149.7919921875, 149.7919921875], "skia800": 1626}, out  # fmt: skip


# 0094: CoreText's GX instances and Apple kern variations (Skia), cross-stream boxes (Mishafi), right-to-left
# kerning and run order (Baghdad, Arabic after Arial Hebrew), a composite entry's hidden face (.SF Bangla after
# system-ui). Safari 27.2's engine on macOS 27.2; macOS 27.2's files and macOS 26.7.3's agree on these.
GX_PROBE = """
  const c = document.createElement('canvas').getContext('2d'), m = (font, s) => { c.font = font; return c.measureText(s); };
  const dom = (css, s) => { const e = document.createElement('span'); e.style.cssText = `position:absolute;white-space:pre;${css}`;
    e.textContent = s; document.body.append(e); const w = e.getBoundingClientRect().width; e.remove(); return w; };
  const mishafi = m('48px Mishafi', '\\u0643\\u062A\\u0628 \\u064A\\u0643\\u062A\\u0628');
  return JSON.stringify({b900: m('900 2048px Skia', 'b').width, ef: dom('font: 400 2048px Skia; font-stretch: 112.5%', 'ef'),
    mishafi: [mishafi.actualBoundingBoxAscent, mishafi.actualBoundingBoxDescent],
    baghdad: m('48px Baghdad', '\\u0645\\u0631\\u062D\\u0628\\u0627 \\u0628\\u0627\\u0644\\u0639\\u0627\\u0644\\u0645').actualBoundingBoxRight,
    arialHebrew: m('48px "Arial Hebrew"', '\\u0645\\u0631\\u062D\\u0628\\u0627 \\u0628\\u0627\\u0644\\u0639\\u0627\\u0644\\u0645').width,
    bangla: m('16px system-ui', '\\u0980').width});
"""


def test_gx_instances_cross_stream_boxes_and_right_to_left_kerning_follow_coretext():
    """Safari 27.2's engine on macOS 27.2: Skia's 'b' at CSS 900 1206 units (gvar's advance point in CoreText's
    arithmetic, FreeType's 1207); 'e'+'f' at font-stretch 112.5% 1995 (kerned -5 at CoreText's F2DOT14 coordinate, -4
    in floating point); Mishafi's box follows CoreText's pen, not HarfBuzz's offsets (24.953125, 10.9375); Baghdad's
    kerning on the glyph to the left (box right 173.0390625); Arabic after Arial Hebrew summed run by run in the text's
    order (211.9190216064453); U+0980 after system-ui in .SF Bangla's default instance (.AppleIndicFont: 9.168)."""
    if "coretext_gx_arithmetic" not in webkit.features():
        pytest.skip("the LDS WebKit prefix here has no coretext_gx_arithmetic (patch 0094)")
    files = ["Skia.ttf", "Mishafi.ttf", "Baghdad.ttc", "ArialHB.ttc", "GeezaPro.ttc", "SFIndia.ttc"]
    if not library_has(files):
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Skia, Mishafi, Baghdad, Arial Hebrew, Geeza Pro, SF")
    faces = ["System Font", ".SF Bangla", "Skia", "Mishafi", "Baghdad", "Arial Hebrew", "Geeza Pro"]
    out = run({"apple_css": "mac", "coretext": "mac"}, GX_PROBE, faces)
    assert out == {"b900": 1206, "ef": 1995, "mishafi": [24.953125, 10.9375], "baghdad": 173.0390625,
                   "arialHebrew": 211.9190216064453, "bangla": 9.168000221252441}, out  # fmt: skip


# 0250: what Safari 27.3 on macOS 27.3 and Safari 27.2 and 27.3.1 on iPhones measure, canvas values at 40 px
TEXT_27_PROBE = """
  const c = document.createElement('canvas').getContext('2d');
  const m = (font, s) => { c.font = font; const r = c.measureText(s);
    return [r.width, r.actualBoundingBoxAscent, r.fontBoundingBoxAscent, r.fontBoundingBoxDescent]; };
  const box = (s) => { const e = document.createElement('span');
    e.style.cssText = 'position:absolute;font:32px sans-serif;line-height:normal;white-space:nowrap';
    e.textContent = s; document.body.append(e); return e.getBoundingClientRect().height; };
  const urdu = document.createElement('canvas'); urdu.lang = 'ur'; document.body.append(urdu);
  const u = urdu.getContext('2d'); u.font = '100px system-ui';
  return JSON.stringify({times: m('40px "Times New Roman"', 'Hamburgefonstiv 0123 AVToWa')[0], arial: m('40px Arial', 'A').slice(2),
    tifinagh: m('40px sans-serif', '\\u2D30')[0], han: m('40px sans-serif', '\\u6F22')[1], hanUI: m('16px system-ui', '\\u6C38')[0],
    kana: m('100px system-ui', '\\u3042')[0], urdu: u.measureText('\\u06AF\\u06BE\\u0691\\u06CC').width,
    staff: m('40px sans-serif', '\\u2695')[0],
    boxes: ['\\u2602\\uFE0F', '\\u26D1\\uFE0F', '\\u2764\\uFE0F', '\\u{1F30D}'].map(box)});
"""


def test_text_of_macos_and_ios_27():
    """The first glyph of a pair takes a 'kern' table's value beside a GPOS without kerning (Times New Roman), Tifinagh
    has advances, PingFang's box is rounded out from the exact outline, Han and Urdu after system-ui are the hidden
    faces'. On iOS an emoji character is an emoji image before any text face has it, kana and Urdu are larger than the
    Mac's, and the lines of Safari 27.3 have the Mac's boxes, those of 27.2 whole pixels rounded up."""
    if not any(str(p).startswith("0250-") for p in (webkit.build_info() or {}).get("patches", [])):
        pytest.skip("the LDS WebKit prefix here has no patch 0250")
    files = ["Times New Roman.ttf", "NotoSansTifinagh-Regular.otf", "PingFangUI.ttc", "SFNS.ttf", "NotoNastaliq.ttc",
             "Menlo.ttc", "Apple Color Emoji.ttc"]  # fmt: skip
    if not library_has(files):
        pytest.skip("LDS_TEST_MAC_FONTS names no font library with Apple's text, system and PingFang fonts")
    faces = ["Times New Roman", "Arial", "Helvetica", "Menlo", "Noto Sans Tifinagh", "PingFang SC", "System Font",
             "Zapf Dingbats", "Apple Symbols", "Hiragino Sans", "Apple Color Emoji", ".PingFang UI SC", ".SF Arabic",
             ".Noto Nastaliq Urdu UI", ".Hiragino Kaku Gothic Interface"]  # fmt: skip
    mac = run({"apple_css": "mac", "coretext": "mac"}, TEXT_27_PROBE, faces)
    common = {"times": 525.78125, "tifinagh": 19.36, "han": 32.71875, "staff": 24.08203125}
    assert {k: mac[k] for k in common} == pytest.approx(common, abs=1e-4), mac
    assert mac["hanUI"] == 15.875486373901367 and mac["arial"] == [36, 8] and mac["boxes"][-1] == 42, mac
    assert mac["urdu"] == pytest.approx(129.65, abs=0.01) and mac["kana"] == pytest.approx(92.336, abs=0.01), mac
    for release, arial, height in (({}, [37, 9], 44), ({"safari27": "ios"}, [36, 8], 42)):
        device = {"apple_css": "ios", "coretext": "ios", "safari_platform": "iphone", **release}
        ios = run(device, TEXT_27_PROBE, faces)
        assert {k: ios[k] for k in common} == pytest.approx(common, abs=1e-4), ios
        assert ios["arial"] == arial and ios["boxes"] == [height] * 4, ios
        assert ios["urdu"] == pytest.approx(155.58, abs=0.01) and ios["kana"] == pytest.approx(93.55, abs=0.01), ios
