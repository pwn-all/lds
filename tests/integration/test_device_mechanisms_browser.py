"""Real Chromium: the device parameters of a profile are what pages observe (font set, audio output format,
CPU throttling incl. a live change, WebGL caps with patch 0005) and the Device Lab verification transport."""

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lds.core.errors import LdsError
from lds.diagnostics.browser import CAPTURE_PAGE, stable_port
from lds.platform.process import still_running
from lds.runtime import control
from lds.runtime.browser.discovery import lds_patch_info
from tests.conftest import NATIVE_CHROME, chromium_or_skip

pytestmark = pytest.mark.chromium

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


@pytest.fixture(autouse=True)
def _need_chromium():
    chromium_or_skip()


@pytest.fixture
def settings(settings):
    if NATIVE.is_file():  # the build native_features() describes, listed also when it is outside /opt/lds-chromium-*
        settings.chromium_path = NATIVE
    return settings


def native_features() -> list[str]:
    """The features LDS uses: none when lds-build.json does not name this binary's SHA-256."""
    return (lds_patch_info(NATIVE) or {}).get("features", []) if NATIVE.is_file() else []


async def start(api, environment, **body):
    p = (await api.post("/profiles", json={"name": "device", "environment": environment, **body})).json()
    assert p.get("validation_state") != "invalid", p
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text
    return p["id"]


async def call(container, pid, method, wait=30, **params):
    return await control.call(container.browsers.socket_path(pid), method, params, timeout=wait)


async def diagnostics(api, pid):
    r = await api.post(f"/profiles/{pid}/diagnostics")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.skipif(shutil.which("fc-list") is None, reason="fontconfig missing")
async def test_font_set_is_all_a_page_can_use(api, container):
    pid = await start(api, {"fonts": {"families": ["DejaVu Serif"]}})
    rep = await diagnostics(api, pid)
    fonts = rep["raw"]["fonts"]
    assert fonts["method"] == "local_font_access" and fonts["families"] == ["DejaVu Serif"], fonts
    assert rep["analysis"]["checks"]["fonts"]["result"] == "match", rep["analysis"]["checks"]["fonts"]
    # CSS: every family renders with the one allowed font (a host font would differ in width)
    widths = await call(
        container,
        pid,
        "evaluate",
        expression="""(() => {
      const c = document.createElement('canvas').getContext('2d');
      return ['"DejaVu Serif"', '"DejaVu Sans Mono"', 'monospace', 'sans-serif'].map(f => {
        c.font = `40px ${f}`; return c.measureText('mmmmmlli1WwQ').width; });
    })()""",
    )
    assert len(set(widths)) == 1, widths
    r = await api.post("/profiles", json={"name": "nofont", "environment": {"fonts": {"families": ["No Such Font"], "auto_substitute": False}}})  # a new profile substitutes by default
    r = await api.post(f"/profiles/{r.json()['id']}/start", params={"wait": True})
    assert r.status_code == 422 and r.json()["code"] == "font_set_empty", r.text


@pytest.mark.skipif(
    not Path("/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf").is_file(), reason="fonts-liberation"
)
async def test_a_linux_identitys_set_shows_no_family_of_this_hosts_rules(api, container):
    """An Android tablet's Chrome in desktop mode presents Linux with its own fonts: a page saw Cousine, Arimo and Tinos,
    which only this host's 30-metric-aliases.conf gives (the set's metric substitutes are Liberation's). The set is
    closed; Chrome's Monospace still resolves within it to a monospace font."""
    ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
    fonts = {"families": ["Arial", "Courier New", "Times New Roman"], "auto_substitute": True}
    pid = await start(api, {"user_agent": ua, "fonts": fonts})
    seen = await call(
        container,
        pid,
        "evaluate",
        expression="""(() => {
      const c = document.createElement('canvas').getContext('2d');
      const w = (f, t = 'mmmmmlli1WwQ') => { c.font = `40px ${f}`; return c.measureText(t).width; };
      const bases = ['monospace', 'serif', 'sans-serif'];
      const names = ['Arial', 'Courier New', 'Cousine', 'Arimo', 'Tinos', 'Liberation Mono'];
      return {present: names.filter((f) => bases.some((b) => w(`"${f}", ${b}`) !== w(b))),
              mono: w('monospace', 'iiii') === w('monospace', 'mmmm')};
    })()""",
    )
    assert seen == {"present": ["Arial", "Courier New"], "mono": True}, seen


# Read through /etc/fonts/conf.d/50-user.conf: the library's copy of DejaVu Serif gets two family names (and its own
# PostScript name: Local Font Access drops duplicates by it).
SCAN_EDIT = """<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd"><fontconfig>
<match target="scan"><test name="file" compare="contains"><string>LabSerif</string></test>
<edit name="family" mode="assign_replace"><string>Lab Serif</string><string>Lab Serif Light</string></edit>
<edit name="postscriptname" mode="assign"><string>LabSerif</string></edit></match>
</fontconfig>"""


@pytest.mark.skipif(shutil.which("fc-list") is None, reason="fontconfig missing")
async def test_font_set_follows_fontconfig_family_names(api, container):
    """A requested name may differ in case or be a font's second family name; pages list the first one."""
    lib = container.settings.data_dir / "fonts"
    lib.mkdir(exist_ok=True)
    shutil.copy("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", lib / "LabSerif.ttf")
    families = ["dejavu SERIF", "Lab Serif Light"]
    p = (await api.post("/profiles", json={"name": "fonts", "environment": {"fonts": {"families": families}}})).json()
    user_conf = container.profiles.paths(p["id"]).home / ".config" / "fontconfig" / "fonts.conf"
    user_conf.parent.mkdir(parents=True)
    user_conf.write_text(SCAN_EDIT)
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200, r.text
    rep = await diagnostics(api, p["id"])
    assert rep["raw"]["fonts"]["families"] == ["DejaVu Serif", "Lab Serif"], rep["raw"]["fonts"]
    assert ["Lab Serif", "Lab Serif Light"] in rep["raw"]["fontconfig"], rep["raw"]["fontconfig"]
    assert rep["analysis"]["checks"]["fonts"]["result"] == "match", rep["analysis"]["checks"]["fonts"]


@pytest.mark.skipif(shutil.which("fc-list") is None, reason="fontconfig missing")
async def test_a_profile_with_the_hosts_identity_shows_the_desktop_fonts_of_the_library(api, container, monkeypatch):
    """A host without the Linux desktop fonts; a profile created before the library had them (nothing stored)
    shows, from its next start, the host's families plus the library's "Noto Color Emoji" (a DejaVu Sans copy renamed
    at scan time), and pages see exactly those."""
    from lds.devicelab.fonts import installed_families

    system = await installed_families()
    if "noto color emoji" in {f.casefold() for f in system}:
        pytest.skip("this host has Noto Color Emoji: the library adds nothing")
    p = (await api.post("/profiles", json={"name": "desktop"})).json()
    assert "fonts" not in p["environment"]
    lib = container.extras["device_lab"].fonts
    shutil.copy("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", lib.dir / "LabEmoji.ttf")

    async def available():  # fc-query reads the file's own name; the scan edit below renames it in the profile
        return system | {"Noto Color Emoji"}

    monkeypatch.setattr(lib, "available_families", available)
    user_conf = container.profiles.paths(p["id"]).home / ".config" / "fontconfig" / "fonts.conf"
    user_conf.parent.mkdir(parents=True)
    user_conf.write_text(SCAN_EDIT.replace("LabSerif", "LabEmoji").replace(
        "<string>Lab Serif</string><string>Lab Serif Light</string>", "<string>Noto Color Emoji</string>"))
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text
    rep = await diagnostics(api, p["id"])
    assert "Noto Color Emoji" in rep["raw"]["fonts"]["families"], rep["raw"]["fonts"]
    allowed = {f.casefold() for names in rep["raw"]["fontconfig"] for f in names}  # the profile's fontconfig
    assert "noto color emoji" in allowed, allowed
    assert allowed <= {f.casefold() for f in system | {"Noto Color Emoji"}}, allowed


@pytest.mark.skipif(shutil.which("pulseaudio") is None, reason="pulseaudio missing")
@pytest.mark.parametrize(("rate", "channels"), [(48000, 6), (44100, 2)])
async def test_audio_output_format_without_a_microphone(api, container, rate, channels):
    pid = await start(api, {"audio_output": {"sample_rate": rate, "channels": channels}})
    rep = await diagnostics(api, pid)
    audio, kinds = rep["raw"]["audio"], [d["kind"] for d in rep["raw"]["media"]["devicesBeforePermission"]]
    assert (audio["sampleRate"], audio["maxChannelCount"]) == (rate, channels), audio
    assert "audiooutput" in kinds and "audioinput" not in kinds, kinds  # speakers only: no microphone appears
    assert rep["analysis"]["checks"]["audio_output"]["result"] == "match"
    assert "audio_channels" not in {n["code"] for n in rep["analysis"]["realism"]["notes"]}
    status = (await api.get(f"/profiles/{pid}/runtime")).json()["audio"]
    if "audio_live" in native_features():  # patch 0068: the output's format in the engine, no PulseAudio sink
        assert status is None, status
    else:
        assert status["source"] is None and status["output"] == {"sample_rate": rate, "channels": channels}, status


BENCH = """(() => { const run = () => { const t = performance.now(); let x = 0;
  for (let i = 0; i < 2e7; i++) x = (x + i * 1.0000001) % 1e9; return performance.now() - t; };
  run(); const s = [run(), run(), run()].sort((a, b) => a - b); return s[1]; })()"""


FRAMES = """new Promise(r => { let n = 0; for (const h of ['127.0.0.1', 'localhost']) {
  const f = document.createElement('iframe'); f.src = `http://${h}:PORT/?frame`; f.onload = () => ++n === 2 && r(1);
  document.body.appendChild(f); } })"""


@pytest.mark.parametrize("automation", [False, True])
async def test_webdriver_follows_the_automation_channel(api, container, lab, automation):
    """LDS's own control pipe is not automation, so without the CDP relay a page, a same-site iframe and a
    cross-site OOPIF read navigator.webdriver false. With the relay and stealth off they read true, as the
    WebDriver spec requires. Stealth is the default with the relay and keeps webdriver false.
    Diagnostics compare it with the run's channel."""
    await lab.start_ip_echo()
    port = lab.endpoints["http_ip_echo"][1]
    pid = await start(api, {}, automation={"cdp_enabled": automation, "stealth": False})
    assert (await call(container, pid, "navigate", url=f"http://127.0.0.1:{port}/"))["ok"]
    await call(container, pid, "evaluate", expression=FRAMES.replace("PORT", str(port)))
    seen = await call(
        container, pid, "evaluate",
        expression="[navigator.webdriver, document.querySelector('iframe').contentWindow.navigator.webdriver]",
    )  # fmt: skip
    sock = container.browsers.socket_path(pid)
    targets = (await control.call(sock, "cdp", {"method": "Target.getTargets"}))["targetInfos"]
    oopif = next(t for t in targets if t["type"] == "iframe" and t["url"].startswith("http://localhost:"))
    seen.append(await call(container, pid, "evaluate", target_id=oopif["targetId"], expression="navigator.webdriver"))
    assert seen == [automation] * 3, seen
    rep = await diagnostics(api, pid)
    check = rep["analysis"]["checks"]["webdriver"]
    assert (check["expected"], check["observed"], check["result"]) == (automation, automation, "match"), check
    issues = {i["code"] for i in (await api.get(f"/profiles/{pid}")).json()["validation"]["issues"]}
    assert ("automation_webdriver" in issues) is automation


async def test_headless_is_reported_not_hidden(api, container):
    """An explicit headless choice stays possible. A build with patch 0080 (headless_ua) sends a headed window's
    User-Agent there, Chrome/ and no HeadlessChrome; an older one keeps Chromium's own token, reported as a realism
    note."""
    pid = await start(api, {"headless": True})
    rep = await diagnostics(api, pid)
    ua, notes = rep["raw"]["navigator"]["userAgent"], {n["code"] for n in rep["analysis"]["realism"]["notes"]}
    assert (await api.get(f"/profiles/{pid}/runtime")).json()["headless"] is True
    if "headless_ua" in native_features():
        assert "HeadlessChrome" not in ua and "Chrome/" in ua and "headless_ua" not in notes, (ua, notes)
    else:
        assert "HeadlessChrome/" in ua and "headless_ua" in notes, (ua, notes)


@pytest.mark.skipif(
    bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or not shutil.which("Xvfb"),
    reason="needs a machine without a display and with Xvfb",
)
async def test_no_display_runs_headed_on_its_own_xvfb(api, container):
    """Without a display the profile gets an LDS-managed Xvfb: a headed Chromium (no HeadlessChrome, nothing
    rewritten), a desktop-sized screen when the profile sets none, and the Xvfb ends with the run."""
    import psutil

    pid = await start(api, {})
    rt = (await api.get(f"/profiles/{pid}/runtime")).json()
    assert rt["headless"] is False and rt["xvfb"]["size"] == "1920x1080", rt
    ua, width, height = await call(container, pid, "evaluate", expression="[navigator.userAgent, screen.width, "
                                   "screen.height]")  # fmt: skip
    assert "HeadlessChrome" not in ua and (width, height) == (1920, 1080), (ua, width, height)
    xvfb = [p for p in psutil.Process(rt["host_pid"]).children() if p.name() == "Xvfb"]
    assert len(xvfb) == 1 and "-auth" in xvfb[0].cmdline()
    await api.post(f"/profiles/{pid}/stop")
    still_running(xvfb, 10)
    assert not xvfb[0].is_running()


PAGE = (b"<meta name=viewport content='width=device-width'><body style='margin:0;background:#00ff00'>"
        b"<script>hits=[];onclick=e=>hits.push([e.clientX,e.clientY,e.isTrusted])</script>")  # fmt: skip


async def serve_page(reader, writer):
    await reader.readuntil(b"\r\n\r\n")
    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: %d\r\n\r\n"
    writer.write(head % len(PAGE) + PAGE)
    await writer.drain()
    writer.close()


def lime_row(rgb: bytes, width: int) -> tuple[int, int, int] | None:
    """The page's top-left on the X screen and its width there: the first run of its lime background in an RGB24
    frame."""
    lime, stride = b"\x00\xff\x00", width * 3
    for y in range(len(rgb) // stride):
        row = rgb[y * stride : (y + 1) * stride]
        i = row.find(lime * 8)
        while i >= 0 and i % 3:  # a match across pixels
            i = row.find(lime * 8, i + 1)
        if i >= 0:
            n = 0
            while row[i + 3 * n : i + 3 * n + 3] == lime:
                n += 1
            return i // 3, y, n
    return None


@pytest.mark.skipif(
    bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    or not (shutil.which("Xvfb") and shutil.which("xdotool") and shutil.which("ffmpeg")),
    reason="needs a machine without a display, with Xvfb, xdotool and ffmpeg",
)
@pytest.mark.parametrize("template", ["android-chrome-phone", "desktop-macos"])
async def test_xvfb_holds_the_whole_window_of_phone_and_retina_profiles(api, container, template):
    """Chrome's window (at least 500 DIP wide: wider than a phone) lies wholly inside the run's Xvfb: an X screenshot
    shows the page's full width at the profile's scale (2.625, 2) and an xdotool click 4 CSS px from its right edge,
    past a screen-sized Xvfb's edge, lands there; pages still see the profile's screen (--lds-screen), not the larger
    X screen. How soon the first frame comes is not this check."""
    pid = await start(api, None, template_id=template)
    env = (await api.get(f"/profiles/{pid}")).json()["environment"]
    rt = (await api.get(f"/profiles/{pid}/runtime")).json()
    sw, sh = (int(n) for n in rt["xvfb"]["size"].split("x"))
    x = {"PATH": os.environ["PATH"], "DISPLAY": rt["xvfb"]["display"],
         "XAUTHORITY": str(container.browsers.tmp_dir(pid) / "Xauthority")}  # fmt: skip

    def run(*argv: str) -> bytes:
        return subprocess.run(argv, env=x, capture_output=True, timeout=60).stdout

    wid = run("xdotool", "search", "--onlyvisible", "--pid", str(rt["browser_pid"])).split()[-1]
    g = dict(kv.split(b"=") for kv in run("xdotool", "getwindowgeometry", "--shell", wid.decode()).split())
    srv = await asyncio.start_server(serve_page, "127.0.0.1", 0)
    assert (await call(container, pid, "navigate", url=f"http://127.0.0.1:{srv.sockets[0].getsockname()[1]}/"))["ok"]
    srv.close()  # not wait_closed: Chrome keeps an idle preconnected socket open
    *seen, iw = await call(container, pid, "evaluate", expression="[screen.width, screen.height, devicePixelRatio, "
                           "innerWidth]")  # fmt: skip
    assert seen == [env["screen"]["width"], env["screen"]["height"], env["device_scale_factor"]], seen
    grab = ("ffmpeg", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0", "-video_size", f"{sw}x{sh}",
            "-i", x["DISPLAY"], "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")  # fmt: skip
    for _ in range(90):  # a phone profile draws its first frame ~100 s after the start (wave-1 site checks)
        if page := lime_row(run(*grab), sw):
            break
        await asyncio.sleep(2)
    else:
        pytest.fail("the page is never painted on the X screen")
    dpr = env["device_scale_factor"]
    run("xdotool", "mousemove", str(page[0] + round((iw - 4) * dpr)), str(page[1] + round(230 * dpr)), "click", "1")
    for _ in range(20):
        if hits := await call(container, pid, "evaluate", expression="hits"):
            break
        await asyncio.sleep(0.5)
    fits = int(g[b"X"]) + int(g[b"WIDTH"]) <= sw and int(g[b"Y"]) + int(g[b"HEIGHT"]) <= sh
    hit = len(hits) == 1 and hits[0][2] and abs(hits[0][0] - (iw - 4)) <= 1 and abs(hits[0][1] - 230) <= 1
    # one assertion with every observation: on a screen-sized Xvfb all three fail, for the same cut-off strip
    assert fits and abs(page[2] - iw * dpr) <= 1 and hit, (g, sw, sh, page, iw * dpr, hits)


@pytest.mark.skipif(
    bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or not shutil.which("Xvfb"),
    reason="needs a machine without a display and with Xvfb",
)
async def test_a_default_profile_on_the_lds_xvfb_has_webgl(api, container):
    """A profile that sets nothing about WebGL still gets a WebGL context on its own Xvfb. Headed there, a
    GPU-less host's Mesa llvmpipe is blocklisted; the registration probe (off in conftest, so run here) sees that and
    WebGL auto renders on SwiftShader."""
    from lds.models.orm import Profile
    from lds.runtime.browser import gpu

    build = await container.browsers.resolve_build(Profile())
    seen = await gpu.probe(Path(build.path), display=False)
    assert seen is not None, "the probe page did not report"
    container.browsers.gpu.update(build.id, seen)
    pid = await start(api, {})
    assert (await api.get(f"/profiles/{pid}/runtime")).json()["xvfb"]
    gl = await call(container, pid, "evaluate", expression="!!document.createElement('canvas').getContext('webgl')")
    assert gl is True


async def test_android_class_profiles_have_no_pdf_viewer(api, container):
    """Chrome on Android shows no PDF plugins and pdfViewerEnabled false (the stock pref); a desktop keeps them,
    also a profile that presented Android before (the pref is removed again)."""
    expr = "[navigator.pdfViewerEnabled, navigator.plugins.length, navigator.mimeTypes.length]"
    android = {"user_agent": "Mozilla/5.0 (Linux; Android 15; Pixel 9a) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/{major}.0.0.0 Mobile Safari/537.36", "mobile": True, "viewport": {"width": 412, "height": 915}}  # fmt: skip
    pid = await start(api, android)
    assert await call(container, pid, "evaluate", expression=expr) == [False, 0, 0]
    rep = await diagnostics(api, pid)
    assert rep["analysis"]["checks"]["pdf_viewer"]["result"] == "match"
    assert (await call(container, await start(api, {}), "evaluate", expression=expr))[0] is True
    await api.post(f"/profiles/{pid}/stop")
    desktop = {"user_agent": None, "mobile": False, "viewport": None}
    assert (await api.patch(f"/profiles/{pid}", json={"environment": desktop})).status_code == 200
    r = await api.post(f"/profiles/{pid}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text
    assert (await call(container, pid, "evaluate", expression=expr))[0] is True


async def test_cpu_performance_is_the_profiles_class_not_the_hosts(api, container, lab):
    """navigator.cpuPerformance is the class Chrome gives the profile's thread count, or the profile's
    own, through Chrome's pref cpu_performance_tier_override (Default/Preferences); without a count: the host's. No OS
    declared: this machine's, so on an Apple-silicon Mac 2 threads are 1 and 8 are 4, as Chrome there (x86: 2, 3)."""
    await lab.start_ip_echo()
    url = f"http://127.0.0.1:{lab.endpoints['http_ip_echo'][1]}/"  # a secure context: the API needs one
    mac = sys.platform == "darwin"  # Apple silicon only
    # an own class unlike the computed one: an x86 Atom's 1 of 4 threads; an Apple M-series' 4 threads are always 2
    own = {"hardware_concurrency": 8, "cpu_performance": 3} if mac else {"hardware_concurrency": 4, "cpu_performance": 1}
    for environment, want in (({"hardware_concurrency": 2}, 1 if mac else 2), ({"hardware_concurrency": 8},
                              4 if mac else 3), ({"hardware_concurrency": 16}, 4), (own, own["cpu_performance"])):  # fmt: skip
        pid = await start(api, environment)
        assert (await call(container, pid, "navigate", url=url))["ok"]
        assert await call(container, pid, "evaluate", expression="navigator.cpuPerformance") == want, environment
        await api.post(f"/profiles/{pid}/stop", params={"wait": True})


ZONE_EVERYWHERE = """(async () => {
  const zone = 'Intl.DateTimeFormat().resolvedOptions().timeZone + " " + new Date(2026, 6, 1).getTimezoneOffset()';
  const worker = new Worker(URL.createObjectURL(new Blob([`postMessage(${zone})`])));
  const inWorker = await new Promise((r) => { worker.onmessage = (e) => r(e.data); });
  return [eval(zone), inWorker];
})()"""
# document.lastModified is now without a Last-Modified header, as local time: Date parses it in the page's zone, so it
# is within a minute of now only when both are the same zone (an hour off and more with the start zone's)
LAST_MODIFIED_NOW = "Math.abs(new Date(document.lastModified) - Date.now()) < 60000"


async def test_the_zone_follows_a_new_exit_mid_session(api, container, lab):
    """(patch 0091, timezone_live): the runtime's zone file moves the running browser to a new exit's
    zone, without DevTools: the open page and its workers at once, a renderer started later from the start;
    document.lastModified with them (ICU's zone, not the TZ the browser started with)."""
    if "timezone_live" not in native_features():
        pytest.skip("the build lacks patch 0091 (timezone_live)")
    await lab.start_ip_echo()
    url = f"http://127.0.0.1:{lab.endpoints['http_ip_echo'][1]}/"
    pid = await start(api, {"timezone": "America/New_York"})
    assert (await call(container, pid, "navigate", url=url))["ok"]
    assert await call(container, pid, "evaluate", expression=ZONE_EVERYWHERE) == ["America/New_York 240"] * 2
    assert await call(container, pid, "timezone.update", timezone="Asia/Tokyo") == {"timezone": "Asia/Tokyo",
                                                                                     "error": None}  # fmt: skip
    for _ in range(20):  # the browser reads the file every second on a best-effort thread: later on a loaded host
        if (seen := await call(container, pid, "evaluate", expression=ZONE_EVERYWHERE)) == ["Asia/Tokyo -540"] * 2:
            break
        await asyncio.sleep(0.5)
    assert seen == ["Asia/Tokyo -540"] * 2, seen  # the open page and its worker, without a reload
    assert await call(container, pid, "evaluate", expression=LAST_MODIFIED_NOW) is True
    tab = (await call(container, pid, "open_url", url=url + "?other"))["target_id"]  # a new tab: often a new renderer
    seen = await call(container, pid, "evaluate", target_id=tab, expression=ZONE_EVERYWHERE)
    assert seen == ["Asia/Tokyo -540"] * 2, seen
    assert await call(container, pid, "evaluate", target_id=tab, expression=LAST_MODIFIED_NOW) is True
    with pytest.raises(LdsError) as err:  # never written: the browser keeps its zone
        await call(container, pid, "timezone.update", timezone="Mars/Olympus_Mons")
    assert err.value.code == "bad_params"


LANGUAGES_NOW = "[navigator.languages.join(','), Intl.DateTimeFormat().resolvedOptions().locale, window.__changes || 0]"
COUNT_CHANGES = "window.addEventListener('languagechange', () => { window.__changes = (window.__changes || 0) + 1 }); 1"


async def test_the_languages_follow_a_new_exit_mid_session(api, container, lab):
    """Patch 0094 (languages_live): the runtime's languages file moves the running browser to a new exit's languages,
    without DevTools: the open page's navigator.languages with a languagechange event and Accept-Language at once. The
    Intl locale stays the start's in the open page and in a renderer started later (another site's), as in Chrome,
    whose Intl locale is its UI locale until a restart (Chrome for Testing 158)."""
    if "languages_live" not in native_features():
        pytest.skip("the build lacks patch 0094 (languages_live)")
    await lab.start_ip_echo()
    port = lab.endpoints["http_ip_echo"][1]
    pid = await start(api, {"timezone": "Europe/Berlin", "languages": ["de-DE", "de", "en-US", "en"], "locale": "de",
                            "follow_exit": False})  # fmt: skip
    assert (await call(container, pid, "navigate", url=f"http://127.0.0.1:{port}/"))["ok"]
    await call(container, pid, "evaluate", expression=COUNT_CHANGES)
    assert await call(container, pid, "evaluate", expression=LANGUAGES_NOW) == ["de-DE,de,en-US,en", "de", 0]
    french = ["fr-FR", "fr", "en-US", "en"]
    got = await call(container, pid, "timezone.update", timezone="Europe/Paris", languages=french)
    assert got == {"timezone": "Europe/Paris", "languages": french, "error": None}, got
    for _ in range(20):  # read every second on the thread pool: later on a loaded host
        if (seen := await call(container, pid, "evaluate", expression=LANGUAGES_NOW))[0] == ",".join(french):
            break
        await asyncio.sleep(0.5)
    assert seen[0] == ",".join(french) and seen[2] >= 1 and seen[1] == "de", seen  # the open page keeps its locale
    tab = (await call(container, pid, "open_url", url=f"http://localhost:{port}/"))["target_id"]  # another site
    seen = await call(container, pid, "evaluate", target_id=tab, expression=LANGUAGES_NOW)
    assert seen[:2] == [",".join(french), "de"], seen  # Chrome's locale too stays until a restart
    raw = (await diagnostics(api, pid))["raw"]
    assert raw["http_headers"]["accept-language"].startswith("fr-FR"), raw["http_headers"]


async def test_portable_rendering_reaches_the_renderers(api, container):
    """P1: the stock switches are on the browser's command line and Skia's reaches every renderer."""
    import psutil

    pid = await start(api, {"portable_rendering": True})
    rt = (await api.get(f"/profiles/{pid}/runtime")).json()
    browser = psutil.Process(rt["browser_pid"])
    assert {"--disable-skia-runtime-opts", "--disable-accelerated-2d-canvas"} <= set(browser.cmdline())
    renderers = [p.cmdline() for p in browser.children(recursive=True) if "--type=renderer" in p.cmdline()]
    assert renderers and all("--disable-skia-runtime-opts" in c for c in renderers)


async def test_cpu_throttling_slows_pages_and_changes_live(api, container):
    pid = await start(api, {"cpu_throttling_rate": 4})
    throttled = await call(container, pid, "evaluate", expression=BENCH, timeout=110, wait=120)
    res = await call(container, pid, "emulation.update", cpu_throttling_rate=None)
    assert res == {"cpu_throttling_rate": None, "error": None}, res  # the rate file every renderer reads (0070)
    full = await call(container, pid, "evaluate", expression=BENCH, timeout=50, wait=60)
    assert throttled >= 2.5 * full, (throttled, full)
    await call(container, pid, "emulation.update", cpu_throttling_rate=4)
    again = await call(container, pid, "evaluate", expression=BENCH, timeout=110, wait=120)
    assert again >= 2.5 * full, (again, full)
    rep = await diagnostics(api, pid)  # its page is throttled too: the runtime gives it more time
    assert rep["analysis"]["checks"]["cpu_throttling_rate"]["result"] == "match", rep["analysis"]["checks"]
    assert rep["raw"]["emulation"]["cpu_throttling_rate"] == 4


async def test_cpu_throttling_survives_targets_leaving_a_shared_renderer(api, container):
    """Throttling is per renderer process and a page or OOPIF leaving it resets it there: the runtime sets it again."""
    pid = await start(api, {"cpu_throttling_rate": 4})
    site_a, site_b = (f"http://{h}:{stable_port(pid)}/diag.js" for h in ("127.0.0.1", "localhost"))
    a = (await call(container, pid, "open_url", url=site_a))["target_id"]
    b = (await call(container, pid, "open_url", url=site_b))["target_id"]
    bench = BENCH.replace("2e7", "1e7")

    async def run(target, expression):
        await call(container, pid, "evaluate", target_id=target, expression=expression, user_gesture=True)
        await asyncio.sleep(1.5)  # detach / navigation events reach the runtime

    async def measure():
        return await call(container, pid, "evaluate", target_id=a, expression=bench, timeout=50, wait=60)

    seen = {"start": await measure()}
    # a same-site OOPIF of another tab is put into A's renderer; removing it detaches its target
    await run(
        b,
        f"""new Promise(r => {{ const f = document.createElement('iframe'); f.src = '{site_a}?x';
        f.onload = () => r(1); document.body.appendChild(f); }})""",
    )
    await run(b, "document.querySelector('iframe').remove(), 1")
    seen["iframe removed"] = await measure()
    # popups share A's renderer: one navigates cross-site (leaves the process), another closes
    await run(a, f"window.w = window.open('{site_a}?c'), 1")
    await run(a, f"window.w.location = '{site_b}?moved', 1")
    seen["popup navigated away"] = await measure()
    await run(a, f"window.w2 = window.open('{site_a}?d'), 1")
    await run(a, "window.w2.close(), 1")
    seen["popup closed"] = await measure()
    await call(container, pid, "emulation.update", cpu_throttling_rate=None)
    full = await measure()
    assert all(v >= 2.5 * full for v in seen.values()), (seen, full)


GL = """(() => { const gl = document.createElement('canvas').getContext('webgl');
  const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 4097, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  return gl.getError() === gl.INVALID_VALUE; })()"""


@pytest.mark.skipif("webgl_caps" not in native_features(), reason="the installed LDS Chromium lacks patch 0005")
async def test_webgl_caps_restrict_extensions_limits_and_webgl2(api, container):
    build = next(b for b in (await api.get("/browser-builds")).json() if b["path"] == str(NATIVE.resolve()))
    # SwiftShader, what headless runs used on a host without a GPU: on an LDS Xvfb Mesa llvmpipe is blocklisted
    sw = {"webgl": "swiftshader"}
    host = (await diagnostics(api, await start(api, sw, browser_build_id=build["id"])))["raw"]["webgl_caps"]
    gone = "EXT_texture_filter_anisotropic"
    assert gone in host["webgl"]["extensions"] and host["webgl"]["limits"]["MAX_TEXTURE_SIZE"] > 4096, host
    caps = {"ext1": [e for e in host["webgl"]["extensions"] if e != gone], "limits": {"MAX_TEXTURE_SIZE": 4096}}
    pid = await start(api, {**sw, "webgl_caps": caps}, browser_build_id=build["id"])
    rep = await diagnostics(api, pid)
    wc, checks = rep["raw"]["webgl_caps"], rep["analysis"]["checks"]
    assert gone not in wc["webgl"]["extensions"] and gone in wc["webgl2"]["extensions"]  # ext2 not restricted
    assert wc["webgl"]["limits"]["MAX_TEXTURE_SIZE"] == wc["webgl2"]["limits"]["MAX_TEXTURE_SIZE"] == 4096, wc
    assert checks["webgl_extensions"]["result"] == checks["webgl_limits"]["result"] == "match", checks
    assert await call(container, pid, "evaluate", expression=GL) is True  # the clamp is enforced, not only reported
    pid = await start(api, {**sw, "webgl_caps": {"webgl2": False}}, browser_build_id=build["id"])
    wc = (await diagnostics(api, pid))["raw"]["webgl_caps"]
    assert wc["webgl2"] is None and wc["offscreen"] == {"webgl": True, "webgl2": False} and wc["webgl"], wc


@pytest.mark.skipif(not CAPTURE_PAGE.is_file(), reason="the capture page is not built (npm run build)")
async def test_devicelab_run_returns_the_capture_page_document(api, container):
    pid = await start(api, {"fonts": {"families": ["DejaVu Serif"]}} if shutil.which("fc-list") else {})
    res = await call(container, pid, "devicelab.run", wait=150, bench=[], fonts=True, timeout=120)
    assert isinstance(res["doc"], dict) and res["doc"].get("format") == "lds.device-snapshot", str(res)[:500]
    assert "applied" in res["emulation"] and res["browser"]
    # each face's names: its first one is the family (fonts-dejavu-extra: "DejaVu Serif,DejaVu Serif Condensed")
    names = {n[0] for n in res["fontconfig"]} if shutil.which("fc-list") else res["fontconfig"]
    assert names == ({"DejaVu Serif"} if shutil.which("fc-list") else None), res["fontconfig"]
    status = await call(container, pid, "status")
    assert [p["url"] for p in status["pages"]] == ["about:blank"]  # the verification tab is closed
