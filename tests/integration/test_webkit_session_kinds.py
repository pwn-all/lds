"""One engine, three kinds of session: WebKitGTK's own (no device), Safari 27.2 and Safari 27.3. What each of them
gives a page where they differ, and that none of them ends the page's process."""

import http.server
import json
import threading

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
IPHONE = {"safari_platform": "iphone", "safari272": "ios", "apple_css": "ios", "render_theme": "ios"}
KINDS = {"stock": {}, "27.2": IPHONE, "27.3": {**IPHONE, "safari27": "ios"}}

# Each function's result, or the exception it ends with
CASES = """const E = async f => { try { return await f() } catch (e) { return e.name + ': ' + e.message } }, out = [];
  const box = css => { const d = document.body.appendChild(document.createElement('div')); d.style.cssText = css; return d };
  const settled = p => Promise.race([p.then(() => 'ok', e => e.name), new Promise(r => setTimeout(() => r('no answer'), 5000))]);
  for (const f of [%s]) out.push(await E(f));
  return JSON.stringify(out);"""


def cases(address, kind, scripts, more=None):
    return page(address, CASES % ", ".join(f"async () => {{ {s} }}" for s in scripts), device={**KINDS[kind], **(more or {})})


@pytest.mark.parametrize("kind", KINDS)
def test_the_limits_of_hyphenation_as_text(url, kind):  # noqa: F811
    """They are longhands of hyphenate-limit-chars in Safari 27.3; writing one of them needs the others' initial values."""
    needs("safari27", "0246")
    got = cases(
        url,
        kind,
        [
            "return box('-webkit-hyphenate-limit-before:3').style.cssText",
            "const d = box(''); d.style.setProperty('-webkit-hyphenate-limit-after', '4'); return d.getAttribute('style')",
            "const s = document.head.appendChild(document.createElement('style')); s.textContent = '.a{-webkit-hyphenate-limit-after:4}';"
            "return s.sheet.cssRules[0].cssText",
            "return box('hyphenate-limit-chars:5 2 3').style.cssText",
        ],
    )
    assert got == [
        "-webkit-hyphenate-limit-before: 3;",
        "-webkit-hyphenate-limit-after: 4;",
        ".a { -webkit-hyphenate-limit-after: 4; }",
        "hyphenate-limit-chars: 5 2 3;" if kind == "27.3" else "",
    ]


@pytest.mark.parametrize("kind", KINDS)
def test_decoration_insets_in_percent(url, kind):  # noqa: F811
    """Safari 27.2 has no such property; WebKitGTK's takes lengths."""
    needs("safari27", "0246")
    read = "getComputedStyle(d).textDecorationInset"
    got = cases(
        url,
        kind,
        [
            "return CSS.supports('text-decoration-inset', '10%')",
            f"const d = box('width:200px;text-decoration-inset:10% 20%'); return [d.style.textDecorationInset, {read}]",
            f"const d = box('width:200px;text-decoration-inset:calc(10% + 2px)'); return {read}",
            f"const d = box('text-decoration-inset:1px 2px'); return {read}",
            f"const d = box('text-decoration-inset:3px 3px'); return {read}",
            f"const d = box('text-decoration-inset:auto'); return {read}",
        ],
    )
    lengths = ["1px 2px", "3px", "auto"]
    assert got == {
        "stock": [False, ["", "0px"], "0px", *lengths],
        "27.2": [False, [None, None], None, None, None, None],
        "27.3": [True, ["10% 20%", "10% 20%"], "calc(10% + 2px)", *lengths],
    }[kind]


@pytest.mark.parametrize("kind", KINDS)
def test_insets_in_percent_shorten_the_line(url, kind):  # noqa: F811
    """The dark pixels under the word, in a canvas: only Safari 27.3 has half of the line."""
    needs("safari27", "0246")
    script = """const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="240" height="60"><foreignObject width="240" height="60">
        <div xmlns="http://www.w3.org/1999/xhtml" style="width:200px;font:20px monospace;color:transparent;text-decoration:underline 4px black;text-decoration-inset:INSET"
        >MMMMMMMMMM</div></foreignObject></svg>`;
      const i = new Image(); i.src = 'data:image/svg+xml,' + encodeURIComponent(svg); await i.decode();
      const c = document.createElement('canvas'); c.width = 240; c.height = 60; const g = c.getContext('2d'); g.drawImage(i, 0, 0);
      const d = g.getImageData(0, 0, 240, 60).data; let from = 240, to = 0;
      for (let x = 0; x < 240; x++) for (let y = 0; y < 60; y++) if (d[(y * 240 + x) * 4 + 3] > 200) { from = Math.min(from, x); to = Math.max(to, x + 1) }
      return [from, to]"""
    (whole_from, whole_to), (from_, to) = cases(
        url, kind, [script.replace("INSET", "0px"), script.replace("INSET", "10% 40%")]
    )
    width = whole_to - whole_from
    assert width > 80
    if kind == "27.3":
        assert abs(from_ - whole_from - width * 0.1) <= 2 and abs(whole_to - to - width * 0.4) <= 2
    else:
        assert (from_, to) == (whole_from, whole_to)


@pytest.mark.parametrize("kind", ["27.2", "27.3"])
def test_the_first_group_of_a_list(url, kind):  # noqa: F811
    """27.2 draws no line above the first group, 27.3 none above a first child."""
    needs("safari27", "0246")
    got = cases(
        url,
        kind,
        [
            "document.body.innerHTML = `<select><option>a</option><optgroup id=g label=x><option>b</option></optgroup>"
            "<optgroup id=h label=y><option>c</option></optgroup></select>`;"
            "return ['g', 'h'].map(i => getComputedStyle(document.getElementById(i)).borderTopWidth)"
        ],
    )
    assert got == [["0px" if kind == "27.2" else "1px", "1px"]]


@pytest.mark.parametrize("kind", ["27.2", "27.3"])
def test_the_icon_of_a_list_has_safaris_glyph(url, kind):  # noqa: F811
    needs("safari27", "0246")
    script = """const s = document.body.appendChild(document.createElement('select')); s.style.appearance = 'base-select';
      return getComputedStyle(s, '::picker-icon').content"""
    assert cases(url, kind, [script]) == ['picker-down / ""']


def test_a_timeline_scope_is_kept_once(url):  # noqa: F811
    """A new style of the element adds no entry, which each later animation would have to go through."""
    needs("safari27", "0248")
    script = """const style = document.head.appendChild(document.createElement('style')), times = [];
      style.textContent = `@keyframes k { from { opacity: 0 } to { opacity: 1 } } #scope { timeline-scope: --t } .x { color: red }
        #source { overflow: auto; height: 50px; scroll-timeline-name: --t } #a { animation: k linear; animation-timeline: --t }`;
      document.body.innerHTML = '<div id=scope><div id=source><div style="height:500px"></div></div><div id=a>a</div></div>';
      const scope = document.getElementById('scope'), a = document.getElementById('a');
      const animate = async () => { const t = performance.now();
        for (let i = 0; i < 1000; i++) { a.style.animationName = i % 2 ? 'none' : 'k'; getComputedStyle(a).opacity }
        times.push(performance.now() - t); await new Promise(r => setTimeout(r, 300)) };
      await animate(); await animate();
      for (let i = 0; i < 20000; i++) { scope.classList.toggle('x'); getComputedStyle(scope).color }
      await animate(); await animate();
      return times"""
    (times,) = cases(url, "27.3", [script])
    assert min(times[2:]) < 3 * min(times[:2]), times


def test_a_reference_with_a_name_from_a_reference(url):  # noqa: F811
    needs("safari27", "0249")
    script = """const d = box(''); d.style.setProperty('--x', 'a var(var(--y))');
      return [...d.attributeStyleMap.get('--x')].map(s => typeof s === 'string' ? s : [s.variable])"""
    assert cases(url, "27.3", [script]) == [["a var(", ["--y"], ")"]]


@pytest.mark.parametrize("kind", KINDS)
def test_touches_a_page_makes(url, kind):  # noqa: F811
    """Safari has a constructor of Touch; WebKitGTK has the interface without one, and events with lists only."""
    needs("safari_platform", "0238")
    got = cases(
        url,
        kind,
        [
            "return [typeof Touch, Touch.length]",
            "return new Touch({identifier: 1, target: document.body, clientX: 7}).clientX",
            "return new TouchEvent('x', {touches: []}).touches?.length ?? null",
            "return new TouchEvent('x', {touches: [5]}).type",
        ],
    )
    if kind == "stock":
        assert got[:2] == [["function", 0], "TypeError: Illegal constructor"] and got[3].startswith("TypeError")
    else:
        assert got[:3] == [["function", 1], 7, 0] and got[3].startswith("TypeError")


def test_pictures_out_of_an_image_decoders_range(url):  # noqa: F811
    """Each request has an answer, whatever its number, and a stream may end without a byte."""
    needs("safari27", "0238")
    decoder = """const c = Object.assign(document.createElement('canvas'), {width: 2, height: 2});
      const data = await (await new Promise(r => c.toBlob(r))).arrayBuffer();
      const d = new ImageDecoder({type: 'image/png', data}); await d.completed;"""
    numbers = ["0", "5", "4294967294", "4294967295", "0"]
    got = cases(
        url,
        "27.3",
        [
            decoder + f"return [{', '.join(f'await settled(d.decode({{frameIndex: {n}}}))' for n in numbers)}]",
            "const d = new ImageDecoder({type: 'image/png', data: new ReadableStream({start(c) { c.close() }})});"
            "return [await settled(d.tracks.ready), await settled(d.completed), await settled(d.decode())]",
        ],
    )
    assert got[0] == ["ok", "DataError", "DataError", "DataError", "ok"]
    assert "ok" not in got[1][2:] and "no answer" not in got[1], got[1]


def test_a_copied_exception_keeps_a_place_that_is_a_position(url):  # noqa: F811
    needs("safari27", "0247")
    script = """const e = new DOMException('m'); e.line = LINE; e.column = COLUMN; e.stack = 's'; e.sourceURL = 'u';
      const c = structuredClone(e); return [c.line, c.column]"""
    pairs = [("7", "9"), ("1e300", "-5"), ("NaN", "4294967296")]
    got = cases(url, "27.3", [script.replace("LINE", a).replace("COLUMN", b) for a, b in pairs])
    assert got == [[7, 9], [4294967295, 0], [0, 4294967295]]


BACK = """const log = [], shown = new Promise(r => addEventListener('pageshow', e => r(e.persisted)));
  navigation.addEventListener('navigateerror', e => log.push('navigateerror'));
  setTimeout(() => { const r = navigation.navigate('/b.html');
    for (const k of ['committed', 'finished']) r[k].then(() => log.push(k), e => log.push(`${k}: ${e.name}`)) }, 50);
  const persisted = await Promise.race([shown, new Promise(r => setTimeout(() => r('no page'), 9000))]);
  await new Promise(r => setTimeout(r, 500));
  return JSON.stringify([persisted, log]);"""


@pytest.fixture
def there_and_back():
    pages = {"/b.html": b"<!doctype html><body><script>onload = () => setTimeout(() => history.back(), 300)</script>"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path, b"<!doctype html><body>")
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("kind", ["27.2", "27.3"])
def test_the_navigation_that_left_a_page_which_came_back(there_and_back, kind):
    """27.3 drops it without a word; 27.2 ends its promises on the way out."""
    needs("safari27", "0249")
    ended = ["committed: AbortError", "finished: AbortError"]
    assert page(there_and_back, BACK, device=KINDS[kind]) == [True, [] if kind == "27.3" else ended]


@pytest.mark.parametrize("locale", ["en-US", "de-DE"])
def test_the_large_viewport_in_any_language(url, locale):  # noqa: F811
    """A page's 100lvh is longer than its 100svh by the browser's bars, whatever the decimal separator is."""
    needs("large_viewport", "0242")
    script = """const read = u => { const e = document.body.appendChild(document.createElement('div'));
      e.style.cssText = `position:absolute;height:100${u}`; return e.getBoundingClientRect().height };
      return JSON.stringify([innerWidth, read('lvh') - read('svh')]);"""
    device = {**KINDS["27.3"], "large_viewport": [980, 82.4]}
    out = webkit.run({"locale": locale}, url, action="call_async", script=script, timeout_ms=60000, device=device)
    width, bars = json.loads(out["result"])
    assert bars == pytest.approx(82.4 * width / 980, abs=0.05)
