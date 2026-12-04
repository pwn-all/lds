"""LDS-patched Chromium on Windows and macOS, win-0033's and mac-0033's --lds-font-render=system (feature
font_render_system): a page's text is Chrome's own text on this host (DirectWrite, CoreText), identical to stock
Chrome's on the same host for the same fonts, on the CPU raster and (Windows) on the GPU's; a closed font set
(FONTCONFIG_FILE, as LDS writes it) still hides every other font of this host from pages, and (Windows) its fallback
follows script and language as stock Chrome's does.

Launched directly (headless, --dump-dom), without LDS profiles. Needs the build (LDS_NATIVE_CHROME) and, for the
comparison, Google Chrome (or Chrome for Testing) of any recent version (LDS_STOCK_CHROME). Windows and macOS."""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tests.conftest import NATIVE_CHROME, SESSION_HEADLESS_FLAGS, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
STOCK = os.environ.get("LDS_STOCK_CHROME")
WIN = sys.platform == "win32"
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="Windows' or macOS' own text stack"),
]

# a Mac's: its classic families, a system UI one, a monospace and a CJK one (PingFang SC: its own text and the fallback)
FAMILIES = (
    ["Arial", "Times New Roman", "Courier New", "Segoe UI", "Tahoma", "Verdana", "Georgia", "Consolas"]
    if WIN
    else ["Arial", "Helvetica", "Times", "Courier", "Helvetica Neue", "Georgia", "Menlo", "PingFang SC"]
)
# What a page draws and measures: canvas pixels (transparent: grayscale; opaque: LCD text), measureText, a DOM span's
# width, and whether a family is there at all (its text against two generic families'); TEXT has characters none of
# these fonts has (their fallback)
PAGE = r"""<pre id=o></pre><script>
const LATIN = 'Cwm fjordbank glyphs vext quiz 0123 ÅÉß', TEXT = '漢字かな한글 ☃';
const fnv = (c) => { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0x811c9dc5;
  for (let i = 0; i < d.length; i++) { h ^= d[i]; h = Math.imul(h, 0x01000193) >>> 0; } return h.toString(16); };
const out = {};
for (const f of FAMILIES) {
  for (const [k, t] of [['latin', LATIN], ['fallback', TEXT]]) {
    const r = {};
    for (const alpha of [true, false]) {
      const c = document.createElement('canvas'); c.width = 720; c.height = 48;
      const x = c.getContext('2d', {alpha}); if (!alpha) { x.fillStyle = '#fff'; x.fillRect(0, 0, 720, 48); }
      x.fillStyle = '#123'; x.font = `24px "${f}"`; x.textBaseline = 'top'; x.fillText(t, 2, 8);
      r[alpha ? 'gray' : 'lcd'] = fnv(c);
      const m = x.measureText(t); r.width = m.width; r.ascent = m.fontBoundingBoxAscent; r.descent = m.fontBoundingBoxDescent;
    }
    const s = document.createElement('span'); s.style.cssText = `font: 24px "${f}"; white-space: pre`; s.textContent = t;
    document.body.appendChild(s); r.dom = s.getBoundingClientRect().width; s.remove();
    out[`${f}|${k}`] = r;
  }
  const x = document.createElement('canvas').getContext('2d'), w = (font) => { x.font = font; return x.measureText(LATIN).width; };
  out[`${f}|present`] = ['monospace', 'serif'].some((g) => w(`72px "${f}", ${g}`) !== w(`72px ${g}`));
}
o.textContent = JSON.stringify(out);
</script>""".replace("FAMILIES", json.dumps(FAMILIES))


# Text Georgia lacks, each in its language: Chrome's fallback picks a family by script and language (Blink's choices
# for the script, then DirectWrite's system fallback with the text's locale). SCRIPT_FONTS: Windows' families with those
# characters (the device's fallback families among them; a closed set's order alone takes one for every language)
SCRIPTS = {"zh-CN": "漢字", "ja": "漢字", "ko": "漢字", "ar": "مرحبا بالعالم", "th": "ภาษาไทย", "und": "☃♞"}
PRIMARY = "Georgia"
SCRIPT_FONTS = [
    "SimSun", "NSimSun", "SimHei", "DengXian", "KaiTi", "FangSong", "Microsoft YaHei", "Microsoft YaHei UI",
    "Microsoft JhengHei", "Microsoft JhengHei UI", "PMingLiU", "MingLiU", "MS Gothic", "MS PGothic", "MS UI Gothic",
    "MS Mincho", "MS PMincho", "Yu Gothic", "Yu Gothic UI", "Yu Mincho", "Meiryo", "Meiryo UI", "Malgun Gothic",
    "Gulim", "Batang", "Dotum", "Segoe UI", "Tahoma", "Arial", "Times New Roman", "Microsoft Sans Serif",
    "Traditional Arabic", "Simplified Arabic", "Sakkal Majalla", "Arabic Typesetting", "Courier New", "Aldhabi",
    "Leelawadee UI", "Leelawadee", "Angsana New", "Cordia New", "Browallia New", "Segoe UI Emoji", "Segoe UI Symbol",
    "Nirmala UI",
]  # fmt: skip
# per language: the pixels of PRIMARY's text (its fallback's); SCRIPTS: {language: text}
FALLBACK = r"""<pre id=o></pre><script>
const fnv = (c) => { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0x811c9dc5;
  for (let i = 0; i < d.length; i++) { h ^= d[i]; h = Math.imul(h, 0x01000193) >>> 0; } return h.toString(16); };
const out = {};
for (const [lang, text] of Object.entries(SCRIPTS)) {
  const c = document.createElement('canvas'); c.width = 400; c.height = 80; c.lang = lang; document.body.appendChild(c);
  const x = c.getContext('2d'); x.lang = lang; x.fillStyle = '#123'; x.font = `40px "${PRIMARY}"`;
  x.textBaseline = 'top'; x.fillText(text, 2, 16); out[lang] = fnv(c); c.remove();
}
o.textContent = JSON.stringify(out);
</script>""".replace("PRIMARY", json.dumps(PRIMARY))
FALLBACK_PAGE = FALLBACK.replace("SCRIPTS", json.dumps(SCRIPTS))
# Plane-1 text (Kana Supplement, Enclosed Alphanumeric Supplement): Blink has no family for it (its "code2001" is
# no Windows font), so DirectWrite's system fallback picks one by the text's locale: Japanese's is neither Yu Gothic
# nor Yu Gothic UI, English's Yu Gothic UI and Segoe UI Symbol, also the closed set's order's families for it
SUPPLEMENT_PAGE = FALLBACK.replace("SCRIPTS", json.dumps(dict.fromkeys(["ja", "en"], "𛀀𛀁🅐🅑")))
# the GPU raster, SwiftShader pinned (the same GPU for both browsers; this host's GPU leaves canvas on the CPU)
GPU = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--enable-gpu-rasterization")


def features() -> set[str]:
    try:
        return set(json.loads(lds_build_json(NATIVE).read_text())["features"])
    except (OSError, ValueError, KeyError):
        return set()


def read(
    chrome: str | Path, *switches: str, env: dict[str, str] | None = None, page: str = PAGE, gpu: bool = False
) -> dict:
    """What `page` reports in `chrome`, headless on the CPU raster (no GPU takes part) or with `gpu` on GPU's, a fresh
    profile: from --dump-dom on Windows, over the DevTools pipe on macOS (stock Chrome 158's --dump-dom crashes there
    over SSH)."""
    with tempfile.TemporaryDirectory(prefix="lds-font-render-") as d:
        html = Path(d) / "page.html"
        html.write_text(page, encoding="utf-8")
        argv = [str(chrome), "--headless", "--no-first-run", *(GPU if gpu else ["--disable-gpu"]),
                f"--user-data-dir={Path(d) / 'profile'}", *SESSION_HEADLESS_FLAGS, *switches]  # fmt: skip
        if not WIN:
            return json.loads(asyncio.run(read_over_pipe([*argv, "--remote-debugging-pipe", html.as_uri()],
                                                         {**os.environ, **(env or {})})))  # fmt: skip
        proc = subprocess.run([*argv, "--dump-dom", html.as_uri()], capture_output=True, text=True, encoding="utf-8",
                              timeout=180, env={**os.environ, **(env or {})})  # fmt: skip
    found = re.search(r'<pre id="o">(.*?)</pre>', proc.stdout, re.S)
    assert found, f"no report: {proc.returncode} {proc.stderr[-2000:]}"
    return json.loads(found.group(1).replace("&quot;", '"').replace("&amp;", "&"))


async def read_over_pipe(argv: list[str], env: dict[str, str]) -> str:
    """PAGE's report from the page `argv` opens, over --remote-debugging-pipe (fds 3 and 4, as lds.runtime.host)."""
    from lds.runtime.browser.cdp import CdpConnection

    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()
    os.dup2(r_in, 200)
    os.dup2(w_out, 201)

    def child_fds() -> None:
        os.dup2(200, 3)
        os.dup2(201, 4)

    proc = await asyncio.create_subprocess_exec(*argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL, env=env, close_fds=True, pass_fds=(3, 4),
                                                preexec_fn=child_fds)  # fmt: skip
    for fd in (r_in, w_out, 200, 201):
        os.close(fd)
    cdp = await CdpConnection.from_fds(r_out, w_in)
    try:
        for _ in range(480):
            pages = [t for t in (await cdp.send("Target.getTargets"))["targetInfos"] if t["type"] == "page"]
            if pages:
                sid = (await cdp.send("Target.attachToTarget", {"targetId": pages[0]["targetId"], "flatten": True}))[
                    "sessionId"]  # fmt: skip
                got = await cdp.send("Runtime.evaluate", {"expression": "document.getElementById('o')?.textContent",
                                                          "returnByValue": True}, session_id=sid)  # fmt: skip
                if text := got["result"].get("value"):
                    return text
            await asyncio.sleep(0.25)
        raise AssertionError("no report")
    finally:
        await cdp.close()
        proc.kill()
        await proc.wait()


def needs_system() -> None:
    chromium_or_skip()
    if "font_render_system" not in features():
        pytest.skip("the build's lds-build.json has no font_render_system")


# this host's identity: --lds-font-platform=win|mac must not bend this host's own text (patch 0033's rules are LDS's)
SYSTEM = ("--lds-font-render=system", f"--lds-font-platform={'win' if WIN else 'mac'}")


@pytest.mark.parametrize("gpu", [False, True], ids=["cpu", "gpu"])
def test_system_text_is_stock_chromes(gpu):
    """Every font, canvas and layout value of PAGE equals stock Chrome's on this host (fallback characters too), on the
    CPU raster and on the GPU's (Skia's Windows text gamma and contrast: grayscale and LCD glyphs on Ganesh). Text of
    about 170 px and more (distance fields, paths) is left out: on SwiftShader it differs run to run in stock Chrome."""
    needs_system()
    if not STOCK:
        pytest.skip("LDS_STOCK_CHROME names Google Chrome (or Chrome for Testing) on this host")
    lds, stock = read(NATIVE, *SYSTEM, gpu=gpu), read(STOCK, gpu=gpu)
    if gpu:  # the GPU drew the canvas: not the CPU raster's pixels
        assert stock["Arial|latin"]["gray"] != read(STOCK)["Arial|latin"]["gray"]
    assert lds == stock, {k: (lds.get(k), stock.get(k)) for k in stock if lds.get(k) != stock.get(k)}


def test_portable_text_is_not_the_hosts_own():
    """Without the switch the page's text is LDS's (Fontations, Linux's rules): not DirectWrite's or CoreText's."""
    needs_system()
    portable, system = read(NATIVE), read(NATIVE, *SYSTEM)
    assert portable["Arial|latin"]["gray"] != system["Arial|latin"]["gray"]


def test_closed_set_hides_this_hosts_fonts_in_system_mode(tmp_path: Path):
    """A profile's closed set (Arial only) in system mode: Arial draws as stock Chrome's, no other family of this host is
    there, and characters Arial lacks find no host font (DirectWrite's or CoreText's fallback would draw them)."""
    needs_system()
    from lds.runtime.browser import emulation

    conf = tmp_path / "fonts.conf"
    conf.write_text(emulation.fontconfig_conf(["Arial"], None, cache=tmp_path / "cache"), encoding="utf-8")
    closed = read(NATIVE, *SYSTEM, env={"FONTCONFIG_FILE": str(conf)})
    host = read(NATIVE, *SYSTEM)
    assert all(host[f"{f}|present"] for f in FAMILIES), host
    # every other family and generic falls back to the one font, so none differs from a generic's text
    assert [f for f in FAMILIES if closed[f"{f}|present"]] == []
    assert closed["Arial|latin"] == host["Arial|latin"]  # the same file, the same DirectWrite or CoreText text
    assert closed["Arial|fallback"]["width"] != host["Arial|fallback"]["width"]  # no host CJK font answers


def test_closed_set_falls_back_by_script_and_language_as_stock_chrome(tmp_path: Path):
    """A closed set of Windows' script fonts (the families stock Chrome falls back to here among them): text its first
    family lacks draws as stock Chrome's with this host's fonts, by script and language (the set's order alone would
    give the three Han texts one family)."""
    needs_system()
    if not STOCK:
        pytest.skip("LDS_STOCK_CHROME names Google Chrome (or Chrome for Testing) on this host")
    from lds.runtime.browser import emulation

    stock = read(STOCK, page=FALLBACK_PAGE)
    assert len({stock[lang] for lang in ("zh-CN", "ja", "ko")}) == 3, stock  # by language here
    conf = tmp_path / "fonts.conf"
    conf.write_text(emulation.fontconfig_conf([PRIMARY, *SCRIPT_FONTS], None, cache=tmp_path / "cache"), "utf-8")
    lds = read(NATIVE, *SYSTEM, env={"FONTCONFIG_FILE": str(conf)}, page=FALLBACK_PAGE)
    assert lds == stock


def test_closed_set_reaches_the_system_fallback_by_language_as_stock_chrome(tmp_path: Path):
    """Text Blink picks no family for goes to DirectWrite's system fallback with the text's locale (win-0033's
    IDWriteFontFallback1 for a closed set): in the closed set of SCRIPT_FONTS it draws as stock Chrome's with this
    host's fonts, one family for Japanese and another for English (the set's order alone gives both one)."""
    needs_system()
    if not STOCK:
        pytest.skip("LDS_STOCK_CHROME names Google Chrome (or Chrome for Testing) on this host")
    from lds.runtime.browser import emulation

    stock = read(STOCK, page=SUPPLEMENT_PAGE)
    assert stock["ja"] != stock["en"], stock
    conf = tmp_path / "fonts.conf"
    conf.write_text(emulation.fontconfig_conf([PRIMARY, *SCRIPT_FONTS], None, cache=tmp_path / "cache"), "utf-8")
    assert read(NATIVE, *SYSTEM, env={"FONTCONFIG_FILE": str(conf)}, page=SUPPLEMENT_PAGE) == stock


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


async def test_a_system_text_session_measures_as_stock_chrome(api, container):
    """The whole path: a profile with environment.font_render=system started by the LDS server (which passes
    --lds-font-render=system to a build with font_render_system) measures PAGE's text as stock Chrome does."""
    needs_system()
    if not STOCK:
        pytest.skip("LDS_STOCK_CHROME names Google Chrome (or Chrome for Testing) on this host")
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from lds.runtime import control

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    env = {"font_render": "system", "platform": "Win32" if WIN else "MacIntel", "headless": True}
    p = (await api.post("/profiles", json={"name": "system-text", "environment": env})).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json().get("status") == "RUNNING", r.text
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sock = container.browsers.socket_path(p["id"])
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{server.server_port}/"}))["ok"]
        seen = json.loads(await control.call(sock, "evaluate", {"expression": "o.textContent", "timeout": 60}))
    finally:
        server.shutdown()
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
    # text metrics and the families there; pixels follow the session's raster (SwiftShader without a desktop)
    metrics = ("width", "ascent", "descent", "dom")

    def pick(d: dict) -> dict:
        return {k: v if k.endswith("|present") else {m: v[m] for m in metrics} for k, v in d.items()}

    got, want = pick(seen), pick(await asyncio.to_thread(read, STOCK))
    assert got == want, {k: (got.get(k), v) for k, v in want.items() if got.get(k) != v}
