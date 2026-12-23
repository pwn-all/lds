"""Small values a page reads that Apple's own libraries and controls decide, as real Safari 27.3 devices give them."""

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_rtc_identity import run
from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
IPHONE = {"safari_platform": "iphone", "safari272": "ios", "safari27": "ios", "apple_css": "ios", "render_theme": "ios"}
MAC = {"safari_platform": "mac", "safari272": "mac", "safari27": "mac"}
APPLE_MATH = {"math_library": webkit.APPLE_MATH}


def test_math_has_the_last_bits_of_apples_library(url):  # noqa: F811
    """An iPhone's and a Mac's Safari alike: libsystem_m's tan, atan and acos, not the correctly rounded values."""
    needs("math_library", "0028")
    got = page(url, """return JSON.stringify([Math.tan(-1e300), Math.atan(0.5), Math.acos(0.12312423423423424),
      Math.asin(0.12312423423423424), Math.cbrt(100), Math.acosh(1e308), Math.tan(Math.PI), Math.tan(Math.PI / 2),
      Object.is(Math.tan(-0), -0), Object.is(Math.atan(-0), -0), Math.atan(Infinity) === Math.PI / 2,
      Math.acos(-1) === Math.PI, Math.acos(1), String([Math.tan(Infinity), Math.acos(1.5), Math.atan(NaN)])])""",
               device=APPLE_MATH)  # fmt: skip
    assert got == [
        -1.4214488238747243, 0.46364760900080615, 1.4473588658278522, 0.12343746096704435, 4.641588833612779,
        709.889355822726, -1.2246467991473532e-16, 1.633123935319537e16, True, True, True, True, 0, "NaN,NaN,NaN",
    ]  # fmt: skip


STEADY = """
const F = 'acos acosh asin asinh atan atanh cbrt cos cosh exp expm1 log log10 log1p log2 sin sinh tan tanh'.split(' '), out = [];
for (const name of [...F, 'pow', 'atan2', 'hypot']) {
    const f = Math[name], own = name === 'atanh' || name[0] === 'a' && /^a(cos|sin)$/.test(name) ? i => (i - 2048) / 2049 : i => 1.1 + i / 700;
    const read = F.includes(name) ? new Function('x', `return Math.${name}(x)`) : new Function('x', `return Math.${name}(x, 3.7)`);
    const cold = Array.from({length: 4096}, (_, i) => F.includes(name) ? Reflect.apply(f, Math, [own(i)]) : Reflect.apply(f, Math, [own(i), 3.7]));
    let changed = 0;
    for (let round = 0; round < 30; ++round) for (let i = 0; i < 4096; ++i) if (!Object.is(read(own(i)), cold[i])) ++changed;
    if (changed) out.push([name, changed]);
}
return JSON.stringify(out);"""


# A Mac's results where the correctly rounded one is another double
APPLE_ROUNDS = {
    "sin(0.77)": 0.6961352386273568,
    "sin(-0.78)": -0.7032794192004103,
    "sin(73.1241)": -0.7626944135856811,
    "cos(-0.77)": 0.7179106696109434,
    "cos(-0.64)": 0.8020957578842925,
    "cos(75.9066)": 0.8735360035017622,
    "tan(-0.76)": -0.9504514606088029,
    "tan(75.9437)": 0.6068982551747719,
    "atan(-0.618)": -0.5535497640327317,
    "atan(31.476)": 1.5390367717600566,
}


def test_math_errs_where_apples_library_does(url):  # noqa: F811
    needs("math_library", "0028")
    script = f"return JSON.stringify([{', '.join('Math.' + call for call in APPLE_ROUNDS)}])"
    assert dict(zip(APPLE_ROUNDS, page(url, script, device=APPLE_MATH), strict=True)) == APPLE_ROUNDS


@pytest.mark.parametrize("library", ["cr", webkit.APPLE_MATH])
def test_maths_does_not_change_when_it_gets_hot(url, library):  # noqa: F811
    """The interpreter, the thunks of a hot call site and compiled code give one result for one number."""
    needs("math_library", "0028")
    assert page(url, STEADY, device={"math_library": library}) == []


def test_css_maths_is_the_same_library(url):  # noqa: F811
    """calc()'s tan() over Math.tan, less one, in units of 2^-52 (a Mac's and an iPhone's, both releases)."""
    needs("math_library", "0028")
    got = page(url, """const e = document.body.appendChild(document.createElement('div'));
      return JSON.stringify([0.1234567, 0.5, 0.7853981, 1.1, 1.9, 2.718, 3.3, 4.56789, 6.1].map(x => {
        e.style.flexGrow = `calc((tan(${x}) / ${Math.tan(x).toPrecision(17)} - 1) * 4503599627370496 + 100000)`;
        return Math.round((parseFloat(getComputedStyle(e).flexGrow) - 100000) * 100) / 100; }))""",
               device=APPLE_MATH)  # fmt: skip
    assert got == [-0.5, 0, 0, -0.5, 0, 0, 0, 0, 0]


GZIP = """const pack = async format => { const s = new Blob(['abc'.repeat(99)]).stream()
    .pipeThrough(new CompressionStream(format)); return new Uint8Array(await new Response(s).arrayBuffer()); };
  const z = await pack('gzip'), back = new Blob([z]).stream().pipeThrough(new DecompressionStream('gzip'));
  return JSON.stringify([[...z.slice(0, 10)], (await new Response(back).text()).length,
    [...(await pack('deflate')).slice(0, 2)]]);"""


@pytest.mark.parametrize(("device", "system"), [(IPHONE, 19), (MAC, 19), ({}, 3)])
def test_gzip_names_apples_system(url, device, system):  # noqa: F811
    """The tenth byte of a gzip header is the system zlib was built for: 19 (Darwin) in Safari, 3 (Unix) otherwise."""
    needs("safari27", "0109")
    header, length, deflate = page(url, GZIP, device=device)
    assert (header, length, deflate) == ([31, 139, 8, 0, 0, 0, 0, 0, 0, system], 297, [120, 94]), header


@pytest.mark.parametrize("width", [390, 980])
def test_the_large_viewport_has_the_browsers_bars(url, width):  # noqa: F811
    """An iPhone's lvh is svh and the 40 px of Safari's bars at a layout as wide as its screen, in proportion at another;
    dvh is svh while they are shown; a frame has no such bars."""
    needs("large_viewport", "0242")
    got = page(url, """const read = d => ['svh', 'lvh', 'dvh', 'vh'].map(u => { const e = d.createElement('div');
        e.style.cssText = `position:absolute;height:100${u}`; d.body.append(e); const h = e.getBoundingClientRect().height;
        e.remove(); return Math.round(h * 100) / 100; });
      const f = document.body.appendChild(document.createElement('iframe')); f.style.height = '200px';
      return JSON.stringify([innerWidth, read(document), read(f.contentDocument)])""",
               device={**IPHONE, "large_viewport": [width, 40]})  # fmt: skip
    wide, (small, large, dynamic, _), frame = got
    assert large == pytest.approx(small + 40 * wide / width, abs=0.02) and dynamic == small, got
    assert len(set(frame)) == 1, got


def test_an_iphones_controls_are_pills(url):  # noqa: F811
    """iOS sets a button's and a select's corner radius in layout: half the smaller side, or 0.175 of it from 45 px on."""
    needs("safari_platform", "0131")
    got = page(url, """const radius = (html) => { document.body.innerHTML = html; const e = document.body.firstChild;
        e.offsetHeight; return getComputedStyle(e).borderTopLeftRadius; };
      return JSON.stringify([
        '<select style="height:32px;width:120px"><option>x</select>', '<button style="height:32px;width:120px">x</button>',
        '<select style="height:50px;width:120px"><option>x</select>',
        '<select style="height:32px;width:120px;border-radius:3px"><option>x</select>'].map(radius))""",
               device=IPHONE)  # fmt: skip
    assert got == ["16px", "16px", "8.75px", "3px"]


def test_codecs_without_parameters_have_no_fmtp_line(url):  # noqa: F811
    """RTCRtpCodec's sdpFmtpLine is absent where Safari has nothing to say, RED's too; setCodecPreferences takes it."""
    got = run(url, """const all = ['audio', 'video'].flatMap(k => [RTCRtpSender, RTCRtpReceiver].flatMap(
        C => C.getCapabilities(k).codecs));
      const p = new RTCPeerConnection(), t = p.addTransceiver('audio'), red = all.find(c => c.mimeType === 'audio/red');
      const opus = all.find(c => c.mimeType === 'audio/opus');
      t.setCodecPreferences([red, opus]);
      const sdp = (await p.createOffer()).sdp;
      return JSON.stringify({empty: all.filter(c => 'sdpFmtpLine' in c && !c.sdpFmtpLine).length,
        without: [...new Set(all.filter(c => !('sdpFmtpLine' in c)).map(c => c.mimeType))].sort(),
        h264: all.filter(c => /640c1f/.test(c.sdpFmtpLine)).length, line: sdp.match(/m=audio.*/)[0].split(' ').slice(3)})""",
              device={**IPHONE, "safari_rtc": True})  # fmt: skip
    assert got["empty"] == 0 and got["line"][0] == "63", got
    without = {"audio/red", "audio/G722", "audio/PCMU", "video/red", "video/rtx", "video/ulpfec"}
    assert without <= set(got["without"]), got
    assert got["h264"] >= 2, got  # High as Safari lists it, whatever encoders the system has besides the build's own
