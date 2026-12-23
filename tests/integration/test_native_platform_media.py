"""A device's codecs, media answers, display, system colors and platform UI in the LDS Chromium build (patch
0049), through real profiles and no DevTools Emulation command or script: an Android phone (its codecs,
MediaCapabilities and WebCodecs hardware answers, display, system colors, window.chrome, BarcodeDetector, WebXR,
V8's heap, Chrome on Android's ICU data, editing behaviour, a 120 Hz frame rate), a Windows PC (a wheel notch through
the X display, its editing behaviour, no XR, classic scrollbars) and a Mac (overlay scrollbars, P3 and HDR). A Device
Lab session of an Android device captured with collector 1.5.0 (synthetic values) is checked against the plan. Needs a
build installed by native/chromium/build.sh with patch 0049 (LDS_NATIVE_CHROME selects it); runs as a regular
user."""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lds.runtime import control
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import NATIVE, PATCHED
from tests.conftest import NATIVE_CHROME, lds_build_json
from tests.integration.test_native_screen_window import x_display

NATIVE_BUILD = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
NEEDED = {"codecs_deny", "media_caps", "display_color", "system_colors", "wheel", "barcode_formats", "webxr",
          "physical_memory", "icu_android", "frame_rate", "window_chrome"}  # fmt: skip


def _manifest() -> dict[str, Any]:
    try:
        return json.loads(lds_build_json(NATIVE_BUILD).read_text())  # type: ignore[no-any-return]
    except (OSError, ValueError):
        return {}


MANIFEST = _manifest()
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not set(MANIFEST.get("features", [])) >= NEEDED, reason=f"no LDS Chromium build with {sorted(NEEDED)}"
    ),
]

UA = {
    "android": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile "
    "Safari/537.36",
    "windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
    "Safari/537.36",
    "macos": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/{major}.0.0.0 Safari/537.36",
}
HINTS = {
    "android": {"platform": "Android", "platform_version": "17.0.0", "mobile": True, "model": "Pixel 9a"},
    "windows": {"platform": "Windows", "platform_version": "19.0.0", "architecture": "x86", "bitness": "64"},
    "macos": {"platform": "macOS", "platform_version": "26.1.0", "architecture": "arm", "bitness": "64"},
}
PHONE = {"screen": {"width": 412, "height": 915}, "viewport": {"width": 412, "height": 839}, "mobile": True,
         "device_scale_factor": 2.625, "max_touch_points": 5, "device_memory": 8}  # fmt: skip
COLORS = {
    "light": {"highlight": "b3d7ffff", "canvas": "fafafaff"},
    "dark": {"highlight": "3f638bff", "canvas": "202124ff"},
}
# what the device's capture page records (capture/src/core/collect/system.ts), in one expression
PROBE = """(async () => {
  const v = document.createElement('video'), a = document.createElement('audio')
  const canplay = { av1: v.canPlayType('video/mp4; codecs="av01.0.05M.08"'), h264: v.canPlayType('video/mp4; codecs="avc1.42E01E"'),
    flac: a.canPlayType('audio/mp4; codecs="flac"') }
  const mse = { av1: MediaSource.isTypeSupported('video/mp4; codecs="av01.0.05M.08"') }
  const caps = {}
  for (const [name, contentType, codec] of [['h264', 'video/mp4; codecs="avc1.640028"', 'avc1.640028'],
      ['vp9', 'video/webm; codecs="vp09.00.10.08"', 'vp09.00.10.08'], ['av1', 'video/mp4; codecs="av01.0.05M.08"', 'av01.0.05M.08']]) {
    const r = await navigator.mediaCapabilities.decodingInfo({ type: 'media-source', video: { contentType, width: 1920,
      height: 1080, bitrate: 8e6, framerate: 30 } })
    const hw = (await VideoDecoder.isConfigSupported({ codec, hardwareAcceleration: 'prefer-hardware' })).supported
    caps[name] = [r.supported, r.smooth, r.powerEfficient, hw]
  }
  // a prefer-hardware decoder that really decodes (this build's software decoder stands in)
  const decoded = await new Promise((res) => { try {
    const d = new VideoDecoder({ output: (f) => { f.close(); res('frame') }, error: (e) => res(e.name) })
    d.configure({ codec: 'vp8', hardwareAcceleration: 'prefer-hardware' })
    d.flush().catch((e) => res(e.name)); setTimeout(() => res(d.state), 3000) } catch (e) { res(e.name) } })
  const mq = (q) => matchMedia(q).matches
  const el = document.createElement('div'); document.body.append(el)
  const color = (k, scheme) => { el.style.colorScheme = scheme; el.style.color = k; return getComputedStyle(el).color }
  const colors = { highlight: color('Highlight', 'light'), canvas: color('Canvas', 'light'),
    accent: color('AccentColor', 'light'), dark_highlight: color('Highlight', 'dark'), dark_canvas: color('Canvas', 'dark'),
    linktext: color('LinkText', 'light') }
  const ed = document.createElement('div'); ed.contentEditable = 'true'
  ed.style.cssText = 'position:absolute;left:-9999px;top:0;white-space:nowrap'; ed.textContent = 'hello world again'
  document.body.append(ed); const s = getSelection(), t = ed.firstChild
  s.collapse(t, 0); s.modify('move', 'forward', 'word'); const word = s.focusOffset
  s.setBaseAndExtent(t, 6, t, 11); s.modify('extend', 'backward', 'lineboundary'); const boundary = [s.anchorOffset, s.focusOffset]
  ed.remove(); s.removeAllRanges()
  const box = document.createElement('div'); box.style.cssText = 'width:100px;height:100px;overflow:scroll'
  document.body.append(box); const scrollbar = box.offsetWidth - box.clientWidth; box.remove()
  // rAF timestamps are begin frame times: on a loaded host frames drop, but two in a row still lie one interval apart
  const raf = await new Promise((res) => { const ts = []; const f = (x) => { ts.push(x); if (ts.length < 121) requestAnimationFrame(f)
    else res(ts.slice(1).map((t, i) => Math.round((t - ts[i]) * 10) / 10)) }; requestAnimationFrame(f) })
  const xr = navigator.xr ? Object.fromEntries(await Promise.all(['inline', 'immersive-vr', 'immersive-ar'].map(async (m) =>
    [m, await navigator.xr.isSessionSupported(m)]))) : null
  return {
    canplay, mse, caps, decoded,
    display: { gamut: ['srgb', 'p3', 'rec2020'].filter((g) => mq(`(color-gamut: ${g})`)), hdr: mq('(dynamic-range: high)'),
               video_hdr: mq('(video-dynamic-range: high)') },
    colors, editing: { word, boundary }, scrollbar, raf_deltas: raf,
    chrome: typeof window.chrome === 'object' ? Object.keys(window.chrome) : null,
    barcode: typeof BarcodeDetector === 'function' ? await BarcodeDetector.getSupportedFormats() : null,
    barcode_detect: typeof BarcodeDetector === 'function' ? await new BarcodeDetector()
      .detect(new ImageData(8, 8)).then((r) => r.length, (e) => e.name) : null,
    xr, heap: performance.memory.jsHeapSizeLimit,
    intl: { date: Intl.DateTimeFormat.supportedLocalesOf(['lo', 'kok', 'de']),
            ja_words: [...new Intl.Segmenter('ja', { granularity: 'word' }).segment('今日は良い天気です')].length },
  }
})()"""
WHEEL_PAGE = b"""<!doctype html><title>lds</title><body style="margin:0"><div style="height:5000px"></div><script>
window.wheels = []; addEventListener('wheel', (e) => wheels.push([e.deltaY, e.deltaMode, e.wheelDeltaY]))</script>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = WHEEL_PAGE if self.path == "/wheel" else b"<!doctype html><title>lds</title><p>platform media"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def page():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)  # 127.0.0.1: a secure context, as the APIs need
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE_BUILD
    return settings


def identity(os_name: str) -> dict[str, Any]:
    major = MANIFEST["chromium_version"].split(".")[0]
    return {"user_agent": UA[os_name].format(major=major), "client_hints": HINTS[os_name]}


async def start(api, container, env: dict[str, Any]):
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    # SwiftShader's bucket on every host: a Windows identity's masked WebGL has none for another OS's GPU
    body = {
        "name": "platform-media",
        "environment": {"webgl": "swiftshader", **env},
        "browser_build_id": builds[str(NATIVE_BUILD.resolve())]["id"],
    }
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING", p
    return p, container.browsers.socket_path(p["id"])


async def run(sock, expression: str) -> Any:
    return await control.call(sock, "evaluate", {"expression": expression, "timeout": 90}, timeout=120)


async def test_a_phone_has_its_codecs_media_answers_display_and_androids_platform(api, container, page):
    env = {**identity("android"), **PHONE, "codecs_deny": ["av1", "flac"], "system_colors": COLORS,
           "media_caps": {"h264": {"power_efficient": True, "hardware": True},
                          "vp8": {"power_efficient": True, "hardware": True},
                          "vp9": {"smooth": True, "power_efficient": False, "hardware": False}}}  # fmt: skip
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        # the codecs the device lacks answer no everywhere; the others stay
        assert seen["canplay"] == {"av1": "", "h264": "probably", "flac": ""} and seen["mse"] == {"av1": False}
        # the device's decodingInfo() answers and its hardware decoders for WebCodecs, decoded by this build
        assert seen["caps"] == {"h264": [True, True, True, True], "vp9": [True, True, False, False],
                                "av1": [False, False, False, False]}, seen["caps"]  # fmt: skip
        assert seen["decoded"] in ("configured", "frame"), seen["decoded"]  # configure() with prefer-hardware works
        # Chrome on a Pixel 9a; (video-dynamic-range) is experimental in Chrome 157: it never matches, on the device too
        assert seen["display"] == {"gamut": ["srgb"], "hdr": True, "video_hdr": False}
        assert seen["colors"]["highlight"] == "rgb(179, 215, 255)" and seen["colors"]["canvas"] == "rgb(250, 250, 250)"
        assert seen["colors"]["dark_canvas"] == "rgb(32, 33, 36)"
        assert seen["colors"]["dark_highlight"] == "rgb(63, 99, 139)"
        assert seen["colors"]["linktext"] == "rgb(0, 0, 238)"  # left out of the capture: Chromium's own
        assert seen["editing"] == {"word": 5, "boundary": [6, 0]} and seen["scrollbar"] == 0  # a phone's overlay
        assert seen["chrome"] == ["loadTimes", "csi"]  # no chrome.app, as Chrome on Android
        assert seen["barcode"] == emulation.ANDROID_BARCODES and seen["barcode_detect"] == 0  # none found, no reject
        assert seen["xr"] == {"inline": True, "immersive-vr": False, "immersive-ar": True}
        # V8's heap of an 8 GiB Android phone (a quarter: about 2 GiB), bucketed by Chrome; this host has 32 GiB
        assert 1.9e9 <= seen["heap"] <= 2.6e9, seen["heap"]
        assert seen["intl"]["date"] == ["lo", "de"] and seen["intl"]["ja_words"] == 6  # Chrome on Android's ICU data
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        # a denied codec still plays in <video> without patch 0051's decoder refusal: its answers alone are plausible
        deny = "bit_exact" if "codecs_deny_decode" in MANIFEST.get("features", []) else "plausible"
        for key, acc in (("codecs_deny", deny), ("system_colors", "bit_exact"), ("media_caps", "plausible"),
                         ("display_color", "plausible"), ("xr_modes", "plausible"), ("icu_data", "class"),
                         ("physical_memory", "plausible"), ("window_chrome", "class")):  # fmt: skip
            assert (report["params"][key], report["accuracy"][key]) == (PATCHED, acc), key
        assert report["params"]["editing"] == NATIVE and report["accuracy"]["editing"] == "bit_exact"
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("icu_edge" not in MANIFEST.get("features", []), reason="needs the extended desktop ICU data")
async def test_extended_desktop_icu_has_distinct_date_and_collation_locales(api, container, page):
    p, sock = await start(api, container, {**identity("windows"), "icu_data": "edge"})
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(
            sock,
            """(() => {
          const locales = ["chr", "kok", "lo", "qu", "ast", "haw", "uz"];
          return [Intl.DateTimeFormat.supportedLocalesOf(locales), Intl.Collator.supportedLocalesOf(locales)];
        })()""",
        )
        assert seen == [["chr", "kok", "qu", "uz"], ["chr", "kok", "lo"]]
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_windows_pc_scrolls_100_px_a_notch_and_edits_as_windows(api, container, page):
    small = {"screen": {"width": 1280, "height": 800}, "viewport": {"width": 800, "height": 500}}
    p, sock = await start(api, container, {**identity("windows"), **small, "device_memory": 8, "max_fps": 120})
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        assert seen["editing"] == {"word": 6, "boundary": [6, 0]}  # Windows skips the space moving a word
        assert seen["scrollbar"] == 15 and seen["display"] == {"gamut": ["srgb"], "hdr": False, "video_hdr": False}
        assert seen["chrome"] == ["loadTimes", "csi", "app"] and seen["barcode"] is None  # no BarcodeDetector there
        assert seen["xr"] == {"inline": True, "immersive-vr": False, "immersive-ar": False}
        assert seen["intl"]["date"] == ["kok", "de"]  # desktop Chrome's ICU data
        assert seen["caps"]["h264"] == [True, True, True, True]  # the class's hardware H.264
        # a 120 Hz display: begin frames 8.33 ms apart, above this host's 60 (16.67 ms). A loaded host drops frames, but
        # rAF times stay on the begin frame grid: an odd multiple of 8.33 ms between two frames cannot happen at 60 Hz
        ticks = [d / (1000 / 120) for d in seen["raf_deltas"]]
        on_grid = [t for t in ticks if abs(t - round(t)) < 0.2]
        assert len(on_grid) >= 0.8 * len(ticks) and any(round(t) % 2 for t in on_grid), seen["raf_deltas"]
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        assert (report["params"]["max_fps"], report["accuracy"]["max_fps"]) == (PATCHED, "class")
        x = await x_display(api, container, p["id"])
        if not (shutil.which("xdotool") and "DISPLAY" in x):
            pytest.skip("no X display or xdotool for a real wheel notch")
        assert (await control.call(sock, "navigate", {"url": page + "wheel"}))["ok"]
        await asyncio.sleep(1)
        xenv = {**os.environ, **x}
        for args in (["mousemove", "300", "300"], ["click", "5"], ["click", "5"]):
            await asyncio.to_thread(subprocess.run, ["xdotool", *args], env=xenv, check=True, timeout=20)
            await asyncio.sleep(0.4)
        await asyncio.sleep(0.6)
        wheels = await run(sock, "wheels")
        assert wheels and all(w == [100, 0, -120] for w in wheels), wheels  # Chrome on Windows: 100 px, 120 a notch
        assert await run(sock, "scrollY") == 100 * len(wheels)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_mac_has_overlay_scrollbars_p3_and_hdr(api, container, page):
    p, sock = await start(api, container, identity("macos"))
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        assert seen["scrollbar"] == 0 and seen["editing"] == {"word": 5, "boundary": [0, 11]}  # a Mac's
        assert seen["display"] == {"gamut": ["srgb", "p3"], "hdr": True, "video_hdr": False}
        assert seen["barcode"] == emulation.MAC_BARCODES and seen["xr"]["immersive-vr"] is False
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


CONTROLS = """(() => {
  document.body.innerHTML = '<select><option>Option</option></select><input type=range><textarea cols=20 rows=2></textarea>'
  const [select, range, area] = document.body.children, css = (e) => getComputedStyle(e)
  document.body.style.font = area.style.font = '16px Arial'
  const text = document.createElement('span')
  text.style.font = css(select).font
  text.textContent = 'Option'
  document.body.append(text)
  // the option's text takes whole device pixels; html.css gives a select 5 px of padding around it and its arrow
  const label = Math.ceil(text.getBoundingClientRect().width * devicePixelRatio) / devicePixelRatio
  return { select: css(select).backgroundColor, range: css(range).color,
    arrow: Math.round(select.getBoundingClientRect().width - label - 5 - 2 * parseFloat(css(select).borderLeftWidth)),
    bar: area.getBoundingClientRect().width - (area.style.overflow = 'hidden', area.getBoundingClientRect().width) }
})()"""


@pytest.mark.skipif("form_controls" not in MANIFEST.get("features", []), reason="needs patch 0155")
@pytest.mark.parametrize(("os_name", "want"), [
    ("macos", {"select": "rgb(255, 255, 255)", "range": "rgb(16, 16, 16)", "arrow": 11, "bar": 16}),
    ("windows", {"select": "rgb(255, 255, 255)", "range": "rgb(16, 16, 16)", "arrow": 15, "bar": 15}),
    ("android", {"select": "rgb(239, 239, 239)", "range": "rgb(157, 150, 142)", "arrow": 15}),
])  # fmt: skip
async def test_form_controls_have_the_platforms_own_styles(api, container, page, os_name, want):
    """linux.css is in Chrome for Linux, ChromeOS and Android only; a Mac's overlay scrollbars give a select's arrow
    and a textarea their widths."""
    env = identity(os_name) | (PHONE if os_name == "android" else {})
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, CONTROLS)
        assert {k: seen[k] for k in want} == want
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_device_lab_session_of_an_android_device_applies_and_checks_its_platform(api, container):
    from lds.diagnostics.browser import CAPTURE_PAGE
    from tests.integration.test_devicelab_sessions import lab_profile, need_patched_build, rows, session
    from tests.integration.test_devicelab_sessions import stop as stop_session

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    await need_patched_build(container)
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())  # collector 1.5.0 values (synthetic)
    lab = await lab_profile(api, doc, enabled_adapters={"webgl": False, "audio": False, "fonts": False})
    s = await session(api, container, lab["id"])
    got = rows(s)
    barcodes = "class" if "barcode_decoder" in MANIFEST.get("features", []) else "plausible"  # detect() (patch 0061)
    for parameter, mechanism, acc in (
        ("display.color_gamut", PATCHED, "bit_exact"), ("display.dynamic_range", PATCHED, "bit_exact"),
        ("capabilities.system_colors", PATCHED, "bit_exact"), ("capabilities.editing", NATIVE, "bit_exact"),
        ("capabilities.window_chrome", PATCHED, "class"), ("capabilities.barcode_formats", PATCHED, barcodes),
        ("capabilities.xr", PATCHED, "plausible"), ("capabilities.scrollbar", NATIVE, "bit_exact"),
        ("capabilities.video_codecs", NATIVE, "bit_exact"),
    ):  # fmt: skip
        row = got[parameter]
        assert (row["result"], row["mechanism"], row["accuracy"]) == ("APPLIED", mechanism, acc), row
    # the fixture's VP8 is a hardware decoder; LDS answers it so too, decoded in software
    assert got["capabilities.media_caps"]["result"] == "APPLIED", got["capabilities.media_caps"]
    assert got["browser.storage_quota_mb"]["result"] == "APPLIED"  # Chromium's static 10 GiB, as the device's
    assert got["capabilities.wheel"]["result"] == "INFO"
    await stop_session(api, s)


def test_the_switch_values_the_backend_passes_are_ones_the_browser_accepts():
    """The browser's startup check (patch 0049's rows) refuses a malformed value: what the backend passes for each
    class starts the build (exit 0 with --version would skip the check, so a headless start that quits is used)."""
    for os_name, extra in (("android", PHONE), ("windows", {"device_memory": 8}), ("macos", {})):
        from lds.schemas.environment import BrowserEnvironmentConfig

        e = BrowserEnvironmentConfig.model_validate({**identity(os_name), **extra, "max_fps": 120,
                                                     "system_colors": COLORS, "codecs_deny": ["ac3"]})  # fmt: skip
        flags = emulation.platform_media_flags(e, frozenset(MANIFEST["features"]))
        user_data = Path(tempfile.gettempdir()) / f"lds-pm-{os.getpid()}"  # a drive-less /tmp hangs on Windows
        out = subprocess.run([str(NATIVE_BUILD), "--headless=new", "--no-sandbox", "--disable-gpu",
                              f"--user-data-dir={user_data}", *flags, "--dump-dom", "about:blank"],
                             capture_output=True, text=True, timeout=120)  # fmt: skip
        shutil.rmtree(user_data, ignore_errors=True)
        assert out.returncode == 0 and "the browser does not start" not in out.stderr, (os_name, flags, out.stderr)
        assert base64.b64decode(next(f for f in flags if f.startswith("--lds-system-colors="))[20:])


HEVC_PROBE = """(async () => {
  const codec = 'hvc1.1.6.L93.B0', type = `video/mp4; codecs="${codec}"`
  const v = document.createElement('video'); v.muted = true; document.body.append(v)
  const played = await new Promise((res) => { v.onloadeddata = () => res([v.videoWidth, v.videoHeight])
    v.onerror = () => res(v.error ? v.error.code : 'error'); setTimeout(() => res('timeout'), 20000); v.src = '/hevc.mp4' })
  const info = await navigator.mediaCapabilities.decodingInfo({ type: 'media-source', video: { contentType: type,
    width: 1920, height: 1080, bitrate: 8000000, framerate: 30 } })
  return { canplay: v.canPlayType(type), mse: MediaSource.isTypeSupported(type), decoding: info.supported,
    webcodecs: (await VideoDecoder.isConfigSupported({ codec })).supported,
    soft: (await VideoDecoder.isConfigSupported({ codec, hardwareAcceleration: 'prefer-software' })).supported, played }
})()"""


@pytest.mark.skipif("hevc_software" not in MANIFEST.get("features", []), reason="no LDS Chromium build with 0058")
@pytest.mark.parametrize("pixel_format", ["yuv420p", "yuv422p10le"])
async def test_a_mac_plays_hevc_with_this_builds_ffmpeg_and_linux_keeps_its_own(api, container, tmp_path, pixel_format):
    """Patch 0058: a Mac identity gets --lds-hevc-decoder=software: HEVC Main is supported everywhere a
    page asks and a clip plays (FFmpeg's decoder); WebCodecs prefer-software still refuses it, as on a Mac. A Linux
    identity keeps this build's own HEVC: none on a host without a hardware decoder."""
    import functools
    from http.server import SimpleHTTPRequestHandler

    encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=False)
    # libx265, else macOS' own HEVC encoder (an FFmpeg built without x265, as the Mac's)
    encoder = next((e for e in (["libx265", "-x265-params", "log-level=error"], ["hevc_videotoolbox"])
                    if f" {e[0]} " in encoders.stdout), None)  # fmt: skip
    if encoder is None:
        pytest.skip("no ffmpeg with libx265 or VideoToolbox to make an HEVC clip")
    rext = pixel_format == "yuv422p10le"
    if rext and (encoder[0] != "libx265" or "media_grid" not in MANIFEST.get("features", [])):
        pytest.skip("HEVC range extensions need libx265 and media_grid")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1", "-c:v",
                    *encoder, "-tag:v", "hvc1", "-pix_fmt", pixel_format, str(tmp_path / "hevc.mp4")], check=True)  # fmt: skip
    (tmp_path / "index.html").write_text("<!doctype html><title>lds</title><p>hevc")
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        # a Mac whose captured media answers lack HEVC (decodingInfo without --lds-media-caps' row): still supported,
        # as canPlayType says, on a host without a hardware decoder too (0058's MediaCapabilities hunk)
        h264_only = {**identity("macos"), "media_caps": {"h264": {"power_efficient": True, "hardware": True}}}
        cases = [(identity("macos"), True), (h264_only, True), ({}, False)]
        probe = HEVC_PROBE
        if rext:
            cases = [({**identity("macos"), "media_grid": {"decode/hevc_422": "EEEEEEEE"}}, True)]
            probe = probe.replace("hvc1.1.6.L93.B0", "hvc1.4.10.L186.B0")
        for env, want in cases:
            p, sock = await start(api, container, env)
            try:
                assert (await control.call(sock, "navigate", {"url": url}))["ok"]
                seen = await run(sock, probe)
                if want:
                    assert seen == {"canplay": "probably", "mse": True, "decoding": True, "webcodecs": True,
                                    "soft": False, "played": [320, 240]}, seen  # fmt: skip
                elif sys.platform.startswith("linux") and not Path("/dev/dri").exists():  # no hardware decoder: no
                    # HEVC, as Chrome on such a Linux PC (Windows' build has Media Foundation's, with its GPU's decoder)
                    assert seen["canplay"] == "" and seen["mse"] is False and seen["played"] == 4, seen
                    assert seen["decoding"] is False, seen
            finally:
                await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
    finally:
        server.shutdown()


AUDIO_3GPP_PROBE = """(() => {
  const a = new Audio(), v = document.createElement('video'), t = 'audio/3gpp'
  return {
    audio: a.canPlayType(t), video: v.canPlayType(t),
    aac: a.canPlayType('audio/3gpp; codecs="mp4a.40.2"'),
    mse: MediaSource.isTypeSupported(t), recorder: MediaRecorder.isTypeSupported(t),
  }
})()"""


@pytest.mark.skipif("media_containers" not in MANIFEST.get("features", []), reason="no LDS Chromium build with 0134")
async def test_audio_3gpp_is_answered_only_with_media_containers(api, container):
    """Patch 0134: --lds-media-containers=audio/3gpp makes <audio>/<video>.canPlayType('audio/3gpp') answer 'maybe'
    while MediaSource and MediaRecorder stay false; without it Chromium keeps ''."""
    for env, want in (
        ({**identity("windows"), "media_containers": ["audio/3gpp"]}, ("maybe", "maybe", "probably")),
        (identity("windows"), ("", "", "")),
    ):
        p, sock = await start(api, container, env)
        try:
            seen = await run(sock, AUDIO_3GPP_PROBE)
            assert seen == {"audio": want[0], "video": want[1], "aac": want[2], "mse": False, "recorder": False}, seen
        finally:
            await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


CHROME_159 = r"""(async () => {
  const probe = async () => {
    const fence = ['Fence','FencedFrameConfig','HTMLFencedFrameElement','fence'].filter(k => k in globalThis)
    const hw = 'prefer-hardware'
    const decode = async (codec, width, height, framerate) => {
      const mime = codec.startsWith('vp09') ? 'webm' : 'mp4'
      const contentType = 'video/' + mime + '; codecs="' + codec + '"'
      const video = {contentType, width, height, framerate, bitrate: 8000000}
      const r = await navigator.mediaCapabilities.decodingInfo({type:'media-source', video})
      const d = await VideoDecoder.isConfigSupported({codec, codedWidth:width, codedHeight:height, hardwareAcceleration:hw})
      return [r.supported, r.smooth, r.powerEfficient, d.supported]
    }
    const avc = 'avc1.640034'
    const sizes = await Promise.all([
      decode(avc,3840,2160,60), decode(avc,7680,4320,30),
      decode('avc1.6E0033',1280,720,30), decode('hvc1.4.10.L186.B0',1280,720,30),
      decode('av01.1.16M.08',1280,720,30), decode('vp09.00.61.08',7680,4320,60)])
    const config = {codec:'avc1.42001f', width:640, height:368, bitrate:1000000, framerate:30, hardwareAcceleration:hw}
    const supported = (await VideoEncoder.isConfigSupported(config)).supported
    const large = (await VideoEncoder.isConfigSupported({...config,codec:avc,width:7680,height:4320})).supported
    const array = new Float32Array(1)
    array[0] = 0 / array[0]
    return {fence, sizes, supported, large, nan:new Uint32Array(array.buffer)[0]}
  }
  const iframe = document.body.appendChild(document.createElement('iframe'))
  const frame = await iframe.contentWindow.eval('(' + probe.toString() + ')()')
  const worker = async src => {
    const url = URL.createObjectURL(new Blob([src], {type:'text/javascript'}))
    const w = new Worker(url)
    try {
      return await new Promise((resolve,reject) => {
        w.onmessage = e => resolve(e.data)
        w.onerror = e => reject(Error(e.message))
        w.postMessage(null)
      })
    } finally { w.terminate(); URL.revokeObjectURL(url) }
  }
  const dedicated = await worker('onmessage = async () => postMessage(await (' + probe.toString() + ')())')
  const wasm = await worker(INSTRUCTION_SOURCE)
  const payment = (await PublicKeyCredential.getClientCapabilities())['extension:payment']
  const ctx = new AudioContext({latencyHint:0.1})
  const audio = [ctx.sampleRate, Math.round(ctx.baseLatency * ctx.sampleRate)]
  await ctx.close()
  function lines(lang,word) {
    const d = document.body.appendChild(document.createElement('div'))
    d.lang = lang
    d.style.cssText = 'width:7ch;font:16px/20px monospace;hyphens:auto'
    d.textContent = word
    return d.offsetHeight / 20
  }
  const hyphen = [lines('bg','непротивоконституционствувателствувайте'),lines('sk','najneobhospodarovateľnejšieho')]
  const rtc = new RTCPeerConnection()
  rtc.addTransceiver('video')
  const offer = (await rtc.createOffer()).sdp
  rtc.close()
  const high = /a=fmtp:\d+ [^\r\n]*profile-level-id=64001f/.test(offer)
  const video = {width:1280,height:720,framerate:30,bitrate:2000000}
  const encode = async (type,contentType) => {
    const r = await navigator.mediaCapabilities.encodingInfo({type,video:{...video,contentType}})
    return [r.supported,r.smooth,r.powerEfficient]
  }
  const webrtc = await encode('webrtc','video/H264;level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=640c34')
  const record = await encode('record','video/webm; codecs="vp8"')
  let frames = 0
  const failed = []
  const out = new VideoEncoder({output: chunk => {if (chunk.byteLength) ++frames},error:e => failed.push(String(e))})
  out.configure({codec:'avc1.640028',width:640,height:368,framerate:30,bitrate:1000000,hardwareAcceleration:'prefer-hardware'})
  const canvas = document.createElement('canvas')
  canvas.width = 640; canvas.height = 368
  canvas.getContext('2d').fillRect(0,0,640,368)
  const f = new VideoFrame(canvas,{timestamp:0})
  out.encode(f,{keyFrame:true}); f.close()
  await out.flush(); out.close()
  return {main:await probe(),frame,dedicated,wasm,payment,audio,hyphen,high,webrtc,record,frames,failed}
})()"""


@pytest.mark.skipif(
    not {"media_grid", "arm_wasm", "webrtc_high", "mac_audio_period", "mac_hyphenation"}
    <= set(MANIFEST.get("features", []))
    or not sys.platform.startswith("linux"),
    reason="needs Linux Chromium with patches 0140 to 0144",
)
async def test_chrome_159_mac_media_and_arm_operations(api, container, page):
    # The capture worker reads raw Wasm memory. Exercise the cold and warmed-up paths.
    source = (Path(__file__).resolve().parents[2] / "capture/public/instruction-set.js").read_text()
    formats = [["VP8", ""], ["H264", "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f"]]
    grid = {
        "decode/h264": "EEEEEESS",
        "hw_decode/h264": "11111100",
        "hw_encode/h264": "11111100",
        "decode/h264_10": "SSSSSSSS",
        "hw_decode/h264_10": "00000000",
        "decode/hevc_422": "EEEEEEEE",
        "hw_decode/hevc_422": "11111111",
        "decode/av1_high": "SSSSSSSS",
        "hw_decode/av1_high": "00000000",
        "decode/vp9": "EEEEEESS",
        "hw_decode/vp9": "11111100",
        "encode_webrtc/h264": "SSSSSSSS",
        "encode_record/vp8": "SSSSSSSS",
    }
    env = {
        **identity("macos"),
        "media_grid": grid,
        "webrtc_codecs": {"send": formats, "receive": formats},
        "api_features": {"FencedFrames": False},  # the device's window has none
        "audio_output": {"sample_rate": 48000, "channels": 2, "buffer_frames": 256},
    }
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, CHROME_159.replace("INSTRUCTION_SOURCE", json.dumps(source)))
        hard, soft = [True, True, True, True], [True, True, False, False]
        for context in ("main", "frame", "dedicated"):
            assert seen[context] == {
                "fence": [],
                "sizes": [hard, soft, soft, hard, soft, soft],
                "supported": True,
                "large": False,
                "nan": 0x7FC00000,
            }, seen[context]
        assert seen["audio"] == [48000, 8192] and seen["payment"] is True
        assert seen["high"] and seen["webrtc"] == seen["record"] == [True, True, False]
        assert seen["frames"] == 1 and not seen["failed"]
        assert seen["hyphen"][0] == 1 and seen["hyphen"][1] > 1
        hot = source.replace("i.f()", "for (let j=0; j<50000; ++j) i.f()")
        warmed = await run(sock, "(async () => {" + hot.split("self.onmessage")[0] + "return await read()})()")
        for result in (seen["wasm"], warmed):
            assert result["nan"] == ["7fc00000"] * 4
            assert (
                result["relaxed"].items()
                >= {
                    "dot_i16": "02ff00017d0147fe40d4c02bbf003802",
                    "dot_add_i32": "03000000c6ffffff03000000fb020000",
                    "swizzle": "0000000000000000000000007f000008",
                    "trunc_s": "00000000ffffff7ffbffffffffffff7f",
                    "trunc_f64_s": "ffffff7fffffff7f0000000000000000",
                    "laneselect_i8": "7ffff08f017f110548489c9c010e040c",
                    "laneselect_i32": "7ffff08f017f110548489c9c010e040c",
                    "min": "0000c07f00000080000000000000c07f",
                    "q15mulr": "ff7f0180852200000000000000000000",
                }.items()
            )
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


SHADER_ROUND = r"""(() => {
  const gl = document.createElement("canvas").getContext("webgl2")
  const program = gl.createProgram()
  function shader(type, text) {
    const s = gl.createShader(type)
    gl.shaderSource(s, "#version 300 es\n" + text)
    gl.compileShader(s)
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s))
    gl.attachShader(program, s)
  }
  shader(gl.VERTEX_SHADER, 'void main(){gl_Position=vec4(0,0,0,1); gl_PointSize=1.;}')
  shader(gl.FRAGMENT_SHADER, 'precision highp float; uniform float a; out vec4 color; void main(){' +
    'color=vec4(round(a),round(5.*a),-round(-a),roundEven(a))/255.;}')
  gl.linkProgram(program)
  gl.useProgram(program)
  gl.uniform1f(gl.getUniformLocation(program, "a"), 0.5)
  gl.viewport(0,0,1,1)
  gl.drawArrays(gl.POINTS,0,1)
  const pixel = new Uint8Array(4)
  gl.readPixels(0,0,1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel)
  return Array.from(pixel)
})()"""


@pytest.mark.skipif("apple_shader_round" not in MANIFEST.get("features", []), reason="needs Apple shader rounding")
@pytest.mark.parametrize(("vendor", "want"), [("Apple", [1, 3, 1, 0]), ("Intel", [0, 2, 0, 0])])
async def test_shader_round_uses_the_apple_tie_rule_only_for_apple(api, container, page, vendor, want):
    env = {
        **identity("macos"),
        "webgl_render": {"math_precise": True},
        "noise": "device",
        "webgl_identity": {"mode": "device", "unmasked_renderer": f"ANGLE ({vendor}, ANGLE Metal Renderer: {vendor})"},
    }
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        assert await run(sock, SHADER_ROUND) == want
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif(
    not {"arm_math", "apple_css_math"} <= set(MANIFEST.get("features", [])),
    reason="needs Chromium with ARM and CSS math",
)
@pytest.mark.parametrize("platform", ["macos", "android", "windows"])
async def test_math_cold_optimized_and_worker(api, container, page, platform):
    if not sys.platform.startswith("linux") or " fma " not in Path("/proc/cpuinfo").read_text():
        pytest.skip("requires x64 with FMA3")
    p, sock = await start(api, container, identity(platform))
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        bits = await run(
            sock,
            """(async () => {
          function values() {
            const hex = n => new BigUint64Array(new Float64Array([n]).buffer)[0].toString(16)
            function literal() { return Math.atan(11 * 0.31 - 9) }
            function variable(x) { return Math.atan(x * 0.31 - 9) }
            const cold = hex(variable(11))
            let sum = 0
            for (let i = 0; i < 50000; ++i) sum += literal() + variable(i % 50)
            return [cold, hex(literal()), hex(variable(11)), Number.isFinite(sum)]
          }
          const url = URL.createObjectURL(new Blob(['postMessage((' + values + ')())'], {type:'text/javascript'}))
          const worker = new Worker(url)
          try {
            const data = await new Promise((resolve,reject) => {
              worker.onmessage = e => resolve(e.data)
              worker.onerror = e => reject(Error(e.message))
            })
            return [values(),data]
          } finally { worker.terminate(); URL.revokeObjectURL(url) }
        })()""",
        )
        expected = "bff64cea113fb4f6" if platform == "windows" else "bff64cea113fb4f7"
        assert bits == [[expected] * 3 + [True]] * 2
        if platform == "macos":
            source = (Path(__file__).resolve().parents[2] / "capture/src/core/collect/deep/cpu.js").read_text()
            fn = "async function cssMath()" + source.split("export async function cssMath()")[1].split("\n}")[0] + "\n}"
            css = await run(sock, f"({fn})()")
            assert css["hypot"] == [0, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0, -0.5, 0, -0.5, -0.5, 0]
            assert css["sin"] == [0, 0, 1, 0, 1, -3.5, -3, 1, -6, 0, 7, -13, 0, -4.5, -100000, 0]
            assert css["cos"] == [0, 0, 0, 0, -1, 1, 0, -16.5, 1, 11, -1, 1, -2, 22, 0, 475]
            assert css["tan"] == [0, 0, -0.5, 1, -0.5, -5.5, 0, 0, 1, 0, -0.5, 1, 0, -42, 1, 0]
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


UNIFORM_DRAW = r"""(async () => {
  const gl = document.createElement("canvas").getContext("webgl2")
  const program = gl.createProgram()
  for (const [type, body] of [
    [gl.VERTEX_SHADER, 'void main(){gl_Position=vec4(0,0,0,1);gl_PointSize=1.;}'],
    [gl.FRAGMENT_SHADER, 'precision highp float;layout(std140) uniform Color {vec4 value;};out vec4 color;void main(){color=value;}']
  ]) {
    const shader = gl.createShader(type)
    gl.shaderSource(shader, "#version 300 es\n" + body)
    gl.compileShader(shader)
    gl.attachShader(program, shader)
  }
  gl.linkProgram(program)
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program))
  gl.useProgram(program)
  gl.uniformBlockBinding(program, gl.getUniformBlockIndex(program, "Color"), 0)
  const b = gl.createBuffer(), u = gl.UNIFORM_BUFFER
  gl.bindBuffer(u,b)
  gl.bufferData(u,512,gl.STATIC_DRAW)
  gl.bufferSubData(u,16,new Float32Array([0,1,0,1]))
  gl.bufferSubData(u,256,new Float32Array([1,0,0,1]))
  gl.viewport(0,0,1,1)
  const draw = offset => {
    gl.bindBufferRange(u,0,b,offset,16)
    const error = gl.getError()
    if (error) return error
    gl.drawArrays(gl.POINTS,0,1)
    const pixel = new Uint8Array(4)
    gl.readPixels(0,0,1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel)
    return Array.from(pixel)
  }
  const adapter = await navigator.gpu.requestAdapter()
  return [gl.getParameter(gl.UNIFORM_BUFFER_OFFSET_ALIGNMENT),draw(256),draw(16),draw(4),
          adapter.limits.minUniformBufferOffsetAlignment]
})()"""


@pytest.mark.skipif("swiftshader_ubo" not in MANIFEST.get("features", []), reason="needs SwiftShader UBO offsets")
@pytest.mark.parametrize("alignment", [16, 256])
async def test_webgl_uniform_offset_and_webgpu_limit(api, container, page, alignment):
    env = {
        **identity("macos"),
        "webgl_render": {"uniform_alignment": alignment},
        "webgpu": "gpu",
        "webgpu_caps": {"limits": {"minUniformBufferOffsetAlignment": 256}},
        "noise": "device",
    }
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        invalid = 0x0501
        assert await run(sock, UNIFORM_DRAW) == [
            alignment,
            [255, 0, 0, 255],
            [0, 255, 0, 255] if alignment == 16 else invalid,
            invalid,
            256,
        ]
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("android_audio_period" not in MANIFEST.get("features", []), reason="needs Android audio periods")
async def test_android_installation_and_audio_periods(api, container, page):
    env = {**identity("android"), **PHONE, "audio_output": {"sample_rate": 48000, "channels": 2, "buffer_frames": 240}}
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(
            sock,
            """(async () => {
          const frames = async (latencyHint,sampleRate) => {
            const c = new AudioContext({latencyHint,sampleRate})
            const n = Math.round(c.baseLatency*c.sampleRate)
            await c.close()
            return n
          }
          const result = [await frames('balanced',48000)]
          for (const rate of [8000,16000,22050,44100,48000,96000,192000])
            result.push(await frames('interactive',rate))
          function features(w) {
            const p = w.document.featurePolicy
            return ['HTMLInstallElement' in w,'InstallResultEvent' in w,
                    p.features().includes('web-app-installation')]
          }
          const frame = document.body.appendChild(document.createElement('iframe'))
          return [features(window),features(frame.contentWindow),result]
        })()""",
        )
        assert seen == [[False] * 3, [False] * 3, [960] + [240] * 7]
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


RTC_HEVC = r"""(async () => {
  const caps = t => t.getCapabilities('video').codecs
  const lines = t => caps(t).map(c => [c.mimeType.slice(6),c.sdpFmtpLine || ''])
  const offer = new RTCPeerConnection()
  offer.addTransceiver('video')
  const sdp = (await offer.createOffer()).sdp
  offer.close()
  async function fallback(name) {
    const a = new RTCPeerConnection(), b = new RTCPeerConnection()
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d')
    const stream = canvas.captureStream(15)
    const timer = setInterval(() => ctx.fillRect(0,0,canvas.width,canvas.height),50)
    const candidates = []
    for (const [from,to] of [[a,b],[b,a]]) from.onicecandidate = e => {
      if (e.candidate) {
        if (to.remoteDescription) to.addIceCandidate(e.candidate)
        else candidates.push([to,e.candidate])
      }
    }
    try {
      const t = a.addTransceiver(stream.getVideoTracks()[0])
      const receive = caps(RTCRtpReceiver)
      const primary = receive.find(c => c.mimeType == 'video/H265' && c.sdpFmtpLine.includes('profile-id=1'))
      const second = receive.find(c => c.mimeType == 'video/' + name)
      t.setCodecPreferences([primary,second])
      await a.setLocalDescription()
      await b.setRemoteDescription(a.localDescription)
      await b.setLocalDescription()
      await a.setRemoteDescription(b.localDescription)
      for (const [to,c] of candidates) await to.addIceCandidate(c)
      const selected = b.localDescription.sdp.match(/m=video .*?SAVPF (\d+) (\d+)/)
      if (!selected) throw Error('both codecs must be negotiated')
      const types = selected.slice(1).map(id => b.localDescription.sdp.match(new RegExp('a=rtpmap:' + id + ' (\\w+)'))[1])
      const start = performance.now()
      while (performance.now()-start < 15000) {
        const stats = await b.getStats()
        for (const r of stats.values()) {
          if (r.type === 'inbound-rtp' && r.framesDecoded > 0)
            return [types,stats.get(r.codecId).mimeType]
        }
        await new Promise(resolve => setTimeout(resolve,100))
      }
      return [types,'timeout']
    } finally {
      clearInterval(timer)
      a.close(); b.close()
      stream.getTracks().forEach(t => t.stop())
    }
  }
  return {send:lines(RTCRtpSender), receive:lines(RTCRtpReceiver), sdp,
          vp8:await fallback('VP8'), h264:await fallback('H264')}
})()"""


@pytest.mark.skipif("webrtc_hevc" not in MANIFEST.get("features", []), reason="needs WebRTC HEVC")
@pytest.mark.parametrize(
    ("platform", "tx", "rx", "main10"),
    [("macos", 186, 180, 180), ("android", 153, 150, 153), ("windows", 153, 150, 153)],
)
async def test_rtc_profiles_offer_and_first_available_encoder(api, container, page, platform, tx, rx, main10):
    def avc(profile, mode=1):
        return ["H264", f"level-asymmetry-allowed=1;packetization-mode={mode};profile-level-id={profile}"]

    def hevc(level, profile=1):
        return ["H265", f"level-id={level};profile-id={profile};tier-flag=0;tx-mode=SRST"]

    common = [["VP8", ""], ["AV1", "level-idx=5;profile=0;tier=0"], ["VP9", "profile-id=0"], ["VP9", "profile-id=2"]]
    common += [avc(p, m) for p in ["42001f", "42e01f", "4d001f"] for m in (1, 0)]
    send = [*common, avc("640034"), hevc(tx)]
    receive = [
        *common,
        ["VP9", "profile-id=1"],
        ["VP9", "profile-id=3"],
        ["AV1", "level-idx=5;profile=1;tier=0"],
        avc("f4001f"),
        avc("f4001f", 0),
        avc("64001f"),
        avc("64001f", 0),
        hevc(rx),
        hevc(main10, 2),
    ]
    env = {**identity(platform), "webrtc_policy": "default", "webrtc_codecs": {"send": send, "receive": receive}}
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, RTC_HEVC)
        assert [c for c in seen["send"] if c[0] == "H265"] == [hevc(tx)]
        assert [c for c in seen["receive"] if c[0] == "H265"] == [hevc(rx), hevc(main10, 2)]
        assert avc("640034") in seen["send"] and avc("64001f", 0) in seen["receive"]
        sdp = seen["sdp"].splitlines()
        assert f"a=fmtp:49 {hevc(rx)[1]}" in sdp and "a=fmtp:50 apt=49" in sdp
        assert next(s for s in sdp if s.startswith("m=video ")).endswith(" 118 119 49 50 122 123 124")
        assert "a=rtpmap:122 red/90000" in sdp and "a=fmtp:123 apt=122" in sdp and "a=rtpmap:124 ulpfec/90000" in sdp
        assert seen["vp8"] == [["H265", "VP8"], "video/VP8"]
        assert seen["h264"] == [["H265", "H264"], "video/H264"]
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


# The last two hyphenation points of a long word, from the longest first line each width leaves
LAST_BREAKS = r"""(() => {
  const words = {it: 'precipitevolissimevolmente', pt: 'inconstitucionalissimamente',
                 da: 'arbejdsmarkedsuddannelserne', el: 'ηλεκτροεγκεφαλογράφημα'}
  const out = {}
  for (const [lang, word] of Object.entries(words)) {
    const d = document.createElement('div'); d.lang = lang; d.textContent = word
    d.style.cssText = 'position:absolute;font:16px/20px monospace;hyphens:auto'
    document.body.append(d)
    const seen = new Set(), range = document.createRange()
    for (let w = word.length - 6; w < word.length; w++) {
      d.style.width = w + 0.5 + 'ch'
      const top = i => { range.setStart(d.firstChild, i); range.setEnd(d.firstChild, i + 1)
                         return range.getBoundingClientRect().top }
      const first = top(0)
      for (let i = 1; i < word.length; i++) if (top(i) > first) { seen.add(i); break }
    }
    out[lang] = [...seen].sort((a, b) => a - b).slice(-2)
    d.remove()
  }
  return out
})()"""


@pytest.mark.skipif("profile_hyphenation" not in MANIFEST.get("features", []), reason="needs profile dictionaries")
@pytest.mark.parametrize("platform", ["macos", "android"])
async def test_profile_dictionary_breaks(api, container, page, platform):
    source = (Path(__file__).resolve().parents[2] / "capture/src/core/collect/deep/text.js").read_text()
    probe = source[source.index("const HYPH =") :].replace("export function hyphenation", "function hyphenation")
    env = identity(platform)
    if platform == "android":
        env.update(PHONE)
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        if platform == "android":
            # This synthetic phone has no captured fonts. Check each available first line ending
            # across widths, including every break used by the phone at 7ch.
            probe = probe.replace("hs.width = '7ch'", "hs.width = width + 'ch'")
            result = await run(
                sock,
                "(() => {const guard=f=>f(); let width=7;\n"
                + probe
                + """
              const {fi,sk} = hyphenation().breaks
              const pl = new Set()
              for (width=4; width<=27; ++width) pl.add(hyphenation().breaks.pl[0])
              return {fi,sk,pl:[...pl]}
            })()""",
            )
            assert result == {"pl": [4, 8, 10, 12, 14, 16, 19, 22, 24, 27], "fi": [], "sk": []}
            return
        result = await run(sock, "(() => {const guard=f=>f();\n" + probe + "\nreturn hyphenation().breaks})()")
        expected = {
            "es": [5, 10, 16, 22],
            "cs": [6, 11, 17, 21, 27],
            "hr": [7, 13, 18, 24, 30],
            "fi": [7, 13, 19, 24, 29, 35],
            "pl": [4, 10, 16, 22, 27],
            "sk": [6, 11, 17, 22, 28],
            "ca": [5, 11, 16],
            "bg": [],
        }
        assert {k: result[k] for k in expected} == expected
        if "arm_resampler" in MANIFEST["features"]:  # the same series: macOS breaks two letters before the end too
            ends = await run(sock, LAST_BREAKS)
            assert ends == {"it": [22, 25], "pt": [23, 26], "da": [23, 26], "el": [19, 21]}
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("bionic_path_length" not in MANIFEST.get("features", []), reason="needs Bionic path lengths")
@pytest.mark.parametrize("platform", ["android", "macos"])
async def test_svg_path_distances(api, container, page, platform):
    p, sock = await start(api, container, identity(platform))
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        result = await run(
            sock,
            """(() => {
          const path = document.createElementNS('http://www.w3.org/2000/svg','path')
          path.setAttribute('d','M10,80 Q52.5,10 95,80 T180,80')
          const pt = path.getPointAtLength(path.getTotalLength()/3)
          path.setAttribute('d','M20,20 A30,50 30 1,0 100,100')
          return [pt.x, pt.y, path.getTotalLength()]
        })()""",
        )
        assert (
            result
            == {
                "android": [70.30093383789062, 51.14019775390625, 235.5672607421875],
                "macos": [70.3009262084961, 51.140193939208984, 235.56723022460938],
            }[platform]
        )
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


PLATFORM_MEDIA = r"""(async () => {
  const audio = {sampleRate:48000,numberOfChannels:2}
  const opus = {...audio,codec:'opus',bitrate:96000}
  async function packets(options) {
    const result = []
    const encoder = new AudioEncoder({output(chunk) {
      const bytes = new Uint8Array(chunk.byteLength)
      chunk.copyTo(bytes)
      result.push(...bytes)
    }, error(e) {throw e}})
    encoder.configure({...opus,...options})
    const data = Float32Array.from({length:19200}, (_,i) => .5*Math.sin(i*.071) + .25*Math.sin(i*i*.00001))
    const sample = new AudioData({...audio,format:'f32',timestamp:0,numberOfFrames:data.length/2,data})
    encoder.encode(sample)
    sample.close()
    await encoder.flush()
    encoder.close()
    if (!result.length) throw Error('empty Opus output')
    return result.join()
  }
  const complexity = (await AudioEncoder.isConfigSupported({...opus,opus:{}})).config.opus.complexity
  const normal = await packets({})
  const encoded = [normal === await packets({opus:{complexity:5}}),normal === await packets({opus:{complexity:9}})]
  const aac = await Promise.all([64000,96000,110000,128000,160000,192000,256000].map(async bitrate =>
      (await AudioEncoder.isConfigSupported({...audio,codec:'mp4a.40.2',bitrate})).supported))
  const ctx = new AudioContext({sampleRate:48000})
  const dest = ctx.createMediaStreamDestination()
  const rec = new MediaRecorder(dest.stream,{mimeType:'audio/mp4; codecs="mp4a.40.2"',audioBitsPerSecond:110000})
  rec.start()
  const rate = rec.audioBitsPerSecond
  rec.stop()
  await ctx.close()
  const periods = []
  for (const latencyHint of ['playback','balanced',.05]) {
    const c = new AudioContext({sampleRate:48000,latencyHint})
    periods.push(Math.round(c.baseLatency*c.sampleRate))
    await c.close()
  }
  const contentType = 'audio/mp4; codecs="mp4a.40.42"'
  const xhe = [new Audio().canPlayType(contentType),MediaSource.isTypeSupported(contentType),
      (await navigator.mediaCapabilities.decodingInfo({type:'file',audio:{contentType}})).supported,
      (await AudioDecoder.isConfigSupported({...audio,codec:'mp4a.40.42'})).supported]
  const codec = 'hvc1.1.6.L93.B0', mimeType = 'video/mp4; codecs="'+codec+'"'
  const record = [MediaRecorder.isTypeSupported(mimeType)]
  try {
    new MediaRecorder(document.createElement('canvas').captureStream(),{mimeType})
    record.push('created')
  } catch (e) {record.push(e.name)}
  const hevc = []
  for (const hardwareAcceleration of ['prefer-software','prefer-hardware']) {
    const config = {codec,hardwareAcceleration,width:1280,height:720,framerate:30}
    const {supported} = await VideoEncoder.isConfigSupported(config)
    const error = await new Promise(resolve => {
      const e = new VideoEncoder({output:()=>resolve(['output']),error:x=>resolve([x.name,x.message])})
      e.configure(config)
      const canvas = new OffscreenCanvas(1280,720)
      canvas.getContext('2d').fillRect(0,0,10,10)
      const frame = new VideoFrame(canvas,{timestamp:0})
      e.encode(frame)
      frame.close()
      e.flush().catch(()=>{})
    })
    hevc.push([supported,...error])
  }
  return {complexity,encoded,aac,rate,periods,xhe,record,hevc}
})()"""


PLATFORM_APIS = r"""(async () => {
  let option = false
  const position = await new Promise((ok,fail) => navigator.geolocation.getCurrentPosition(
    p=>ok([p.coords.accuracy,'accuracyMode' in p,'accuracyMode' in p.coords]),
    e=>fail(Error(e.message)), {get accuracyMode(){option=true;return 'approximate'},timeout:5000}))
  const keys = await PaymentRequest.getSecurePaymentConfirmationCapabilities()
  const payment = [keys.browserBoundKeyHardware,await PaymentRequest.securePaymentConfirmationAvailability(),
      (await PublicKeyCredential.getClientCapabilities())['extension:payment']]
  const connected = 'connected' in SerialPort.prototype
  const installation = ['install' in navigator,'HTMLInstallElement' in window,'oninstallresult' in window]
  const d = document.body.appendChild(document.createElement('div'))
  d.lang = 'en-US'
  d.style.cssText = 'width:6ch;font:16px/20px monospace;hyphens:auto'
  d.textContent = 'internationalization'
  const lines = d.offsetHeight
  d.style.hyphens = 'none'
  const hyphen = lines > d.offsetHeight
  const eye = 'EyeDropper' in window
  return {option,position,payment,connected,installation,hyphen,eye}
})()"""


@pytest.mark.skipif("ai_models" not in MANIFEST.get("features", []), reason="needs the built-in model's answer")
@pytest.mark.parametrize(
    ("platform", "memory", "model"),
    [
        ("macos", 16, "downloadable"),
        ("windows", 16, "downloadable"),
        ("windows", 8, "unavailable"),
        ("android", 8, None),
    ],
)
async def test_built_in_model_waits_to_be_downloaded(api, container, page, platform, memory, model):
    env = {**identity(platform), "device_memory": memory}
    env["client_hints"] = {**env["client_hints"], "brand": "Google Chrome"}
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        answers = await run(
            sock,
            """(async () => [
              ...await Promise.all(['LanguageModel', 'Summarizer'].map(n => globalThis[n]?.availability() ?? null)),
              await (globalThis.SpeechRecognition ?? webkitSpeechRecognition).available({langs: ['en-US'], processLocally: true}),
            ])()""",
        )
        assert answers == [model, model, "unavailable" if platform == "android" else "downloadable"]
        if model:
            # asked without a click: the download needs one, and a device without the model has nothing to ask for
            created = await run(
                sock,
                """Promise.all(['LanguageModel', 'Summarizer'].map(
                  n => globalThis[n].create().then(() => 'session', e => e.name)))""",
            )
            assert created == ["NotAllowedError" if model == "downloadable" else "NotSupportedError"] * 2
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("audio_encoder_defaults" not in MANIFEST.get("features", []), reason="needs platform encoders")
@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_platform_audio_packets_and_video_errors(api, container, page, platform):
    android, windows = platform == "android", platform == "windows"
    period = {"android": 240, "macos": 256, "windows": 480}[platform]
    env = {
        **identity(platform),
        "audio_output": {"sample_rate": 48000, "channels": 2, "buffer_frames": period},
        "media_grid": {"hw_encode/hevc": "11111100"},
    }
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        result = await run(sock, PLATFORM_MEDIA)
        assert (
            result["periods"]
            == {"android": [1024, 960, 2432], "macos": [1024, 480, 2432], "windows": [960, 480, 2400]}[platform]
        )
        assert result["complexity"] == (5 if android else 9)
        assert result["encoded"] == [android, not android]
        assert result["aac"] == ([False, True, False, True, True, True, False] if windows else [True] * 7)
        assert result["rate"] == (128000 if windows else 110000)
        xhe = "xhe_aac" in MANIFEST.get("features", []) and emulation.xhe_aac(BrowserEnvironmentConfig(**env))
        assert result["xhe"] == (["probably", True, True, True] if xhe else ["", False, False, False])
        # HEVC Main of the device's hardware, and of a Mac's system in software, comes from patch 0196's encoder
        built = "hevc_encoder" in MANIFEST.get("features", [])
        assert result["record"] == ([True, "created"] if built else [False, "NotSupportedError"])
        for (supported, *said), available in zip(result["hevc"], [platform == "macos", True], strict=True):
            assert supported is (built and available)
            error = "Encoder initialization error." if available else "Encoder creation error."
            assert said == (["output"] if supported else ["OperationError", error])
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


PLAY_XHE = r"""(async () => {
  const bytes = Uint8Array.from(atob(CLIP), c => c.charCodeAt(0)), type = 'audio/mp4; codecs="mp4a.40.42"'
  const played = async (a, src) => {
    a.muted = true  // a muted video element plays without a press; the decoder runs all the same
    a.src = src
    await new Promise((ok, no) => { a.oncanplaythrough = ok; a.onerror = () => no(Error(a.error.message)) })
    await a.play()
    await new Promise(r => setTimeout(r, 400))
    a.pause()
    return [a.currentTime > 0.1, a.webkitAudioDecodedByteCount > 0, Math.round(a.duration * 10) / 10]
  }
  const file = await played(document.createElement('video'), URL.createObjectURL(new Blob([bytes], {type: 'audio/mp4'})))
  const source = new MediaSource(), a = document.createElement('video')
  source.onsourceopen = async () => {
    const b = source.addSourceBuffer(type)
    b.appendBuffer(bytes)
    await new Promise(r => (b.onupdateend = r))
    source.endOfStream()
  }
  return [file, await played(a, URL.createObjectURL(source))]
})()"""


@pytest.mark.skipif("xhe_aac" not in MANIFEST.get("features", []), reason="needs xHE-AAC")
async def test_a_mac_plays_xhe_aac_from_a_file_and_a_media_source(api, container, page):
    clip = Path(__file__).resolve().parents[1] / "fixtures" / "xhe_aac_tone.mp4"  # 0.75 s of two sines, made by exhale
    p, sock = await start(api, container, identity("macos"))
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        file, source = await run(sock, PLAY_XHE.replace("CLIP", repr(base64.b64encode(clip.read_bytes()).decode())))
        assert file == source == [True, True, 0.8], (file, source)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("offline_hyphenation" not in MANIFEST.get("features", []), reason="needs offline dictionaries")
@pytest.mark.parametrize(("platform", "version"), [("android", 16), ("android", 17), ("macos", 26), ("windows", 19)])
async def test_platform_permissions_and_features(api, container, page, platform, version):
    android = platform == "android"
    auth = platform == "macos"
    env = {
        **identity(platform),
        "user_agent": UA[platform].format(major=158),
        "client_hints": {**HINTS[platform], "platform_version": f"{version}.0.0"},
        "geolocation": {"latitude": 0, "longitude": 0, "accuracy": 90},
        "webauthn": {"uvpaa": auth},
        "blocked_permissions": ["window-management"] if android else [],
        "physical_memory": 4096,
        "disable_background_networking": True,
    }
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        state = await run(sock, "navigator.permissions.query({name:'window-management'}).then(p=>p.state)")
        assert state == ("denied" if android else "prompt")
        await control.call(
            sock,
            "cdp",
            {
                "method": "Browser.grantPermissions",
                "params": {"origin": page.rstrip("/"), "permissions": ["geolocation"]},
            },
        )
        result = await run(sock, PLATFORM_APIS)
        assert result["option"] is android
        assert result["position"] == [90, False, False]
        assert result["connected"] is not android
        assert result["eye"] is (not android or version >= 17)
        assert result["installation"] == [not android] * 3
        assert result["payment"] == [
            False,
            "available" if auth else "unavailable-no-user-verifying-platform-authenticator",
            True,
        ]
        assert result["hyphen"]
        assert await run(sock, "performance.memory.jsHeapSizeLimit / 2**20") == (1048 if android else 2144)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("android_ice" not in MANIFEST.get("features", []), reason="needs Android ICE addresses")
@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_profile_host_candidates(api, container, page, platform):
    import ipaddress

    import psutil

    p, sock = await start(api, container, {**identity(platform), "webrtc_policy": "default"})
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        gather = """(async () => {
            const pc = new RTCPeerConnection()
            pc.createDataChannel('test')
            const hosts = [], costs = []
            const done = new Promise(r=>pc.onicecandidate = ({candidate:c})=>{
              if (!c) r()
              else if (c.type === 'host') {
                hosts.push(c.address)
                costs.push(/ network-cost (\\d+)/.exec(c.candidate)?.[1] ?? null)
              }
            })
            await pc.setLocalDescription()
            await done
            const kinds = [...await pc.getStats()].flatMap(([, s]) =>
              s.type === 'local-candidate' && s.candidateType === 'host' ? [s.networkType] : [])
            pc.close()
            return [[...new Set(hosts)], [...new Set(kinds)], [...new Set(costs)]]
        })()"""
        hosts, kinds, _ = await run(sock, gather)
        assert hosts
        if platform == "android":
            assert kinds == ["unknown"]  # Chrome on Android lists no network before a permission
            assert len(hosts) == 1 and hosts == (await run(sock, gather))[0]
            assert ipaddress.ip_address(hosts[0]) in ipaddress.ip_network("192.168.0.0/16")
            assert hosts[0] not in {entry.address for entries in psutil.net_if_addrs().values() for entry in entries}
        else:
            assert all(host.endswith(".local") for host in hosts)
        params = {"origin": page.rstrip("/"), "permissions": ["audioCapture"]}
        await control.call(sock, "cdp", {"method": "Browser.grantPermissions", "params": params})
        shown, kinds, costs = await run(sock, gather)
        assert (kinds, costs) == ((["ethernet"], [None]) if platform == "windows" else (["wifi"], ["10"])), shown
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("editing_shortcuts" not in MANIFEST.get("features", []), reason="needs platform editing")
@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_platform_input_and_manifest(tmp_path, platform):
    """Use a private headless clipboard and observe the browser's automatic manifest requests."""
    from playwright.async_api import async_playwright

    from lds.schemas.environment import BrowserEnvironmentConfig

    android, mac, win = platform == "android", platform == "macos", platform == "windows"
    hits = []
    manifest = {
        "name": "Example",
        "short_name": "Example",
        "display": "standalone",
        "start_url": "/",
        "icons": [
            {"src": f"/{purpose}.png", "type": "image/png", "sizes": "512x512", "purpose": purpose}
            for purpose in ("any", "maskable")
        ],
        "screenshots": [
            {"src": f"/{size}.png", "type": "image/png", "sizes": "512x512", "form_factor": size}
            for size in ("wide", "narrow")
        ],
    }

    class App(_Handler):
        def do_GET(self):
            hits.append(self.path)
            if self.path == "/manifest.json":
                mime, body = "application/manifest+json", json.dumps(manifest).encode()
            elif self.path.endswith(".png"):
                mime, body = "image/png", image
            else:
                mime, body = (
                    "text/html",
                    b'<!doctype html><link rel="manifest" href="/manifest.json"><input value="two words">',
                )
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    env = BrowserEnvironmentConfig.model_validate(identity(platform))
    flags = emulation.chromium_flags(env) + emulation.platform_flags(env, MANIFEST)
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(tmp_path),
            executable_path=str(NATIVE_BUILD),
            args=flags,
            headless=True,
            permissions=["clipboard-read", "clipboard-write"],
        )
        try:
            tab = await context.new_page()
            image = base64.b64decode(
                await tab.evaluate("""() => {
              const c=document.createElement('canvas')
              c.width=c.height=512
              c.getContext('2d').fillRect(0,0,512,512)
              return c.toDataURL().split(',')[1]
            }""")
            )
            with ThreadingHTTPServer(("127.0.0.1", 0), App) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    await tab.goto(f"http://127.0.0.1:{server.server_port}/")
                    for _ in range(100):
                        if ("/narrow.png" if android else "/any.png") in hits:
                            break
                        await asyncio.sleep(0.1)
                    assert "/manifest.json" in hits and ("/maskable.png" if android else "/any.png") in hits, hits
                    assert ("/narrow.png" in hits) == android and "/wide.png" not in hits, hits
                    await tab.evaluate("""() => {
                       window.events = []
                       for (const name of ['mousedown','mouseup','contextmenu'])
                         addEventListener(name,e=>{events.push(name); if(name==='contextmenu') e.preventDefault()})
                    }""")
                    await tab.mouse.click(300, 100, button="right")
                    assert await tab.evaluate("events") == (
                        ["mousedown", "mouseup", "contextmenu"] if win else ["mousedown", "contextmenu", "mouseup"]
                    )
                    await tab.evaluate("events.length=0")
                    await tab.keyboard.down("Control")
                    await tab.mouse.click(300, 100)
                    await tab.keyboard.up("Control")
                    assert ("contextmenu" in await tab.evaluate("events")) == mac
                    field = tab.locator("input")
                    await field.focus()
                    await field.evaluate("el=>el.setSelectionRange(9,9)")
                    await tab.keyboard.press("Meta+a" if mac else "Control+a")
                    assert await field.evaluate("el=>[el.selectionStart,el.selectionEnd]") == [0, 9]
                    await field.evaluate("el=>el.setSelectionRange(9,9)")
                    await tab.keyboard.press(
                        "Alt+ArrowLeft" if android else "Alt+Backspace" if mac else "Control+Backspace"
                    )
                    assert await field.evaluate("el=>el.selectionStart") == (0 if android else 4)
                    if win:
                        await tab.keyboard.press("Alt+Backspace")
                        assert await field.input_value() == "two words"
                    await tab.set_content(
                        "<style>body{margin:0}div{font:20px monospace}</style><div contenteditable>one two three</div>"
                    )
                    await tab.mouse.dblclick(60, 10)
                    assert await tab.evaluate("getSelection().toString()") == ("two " if win else "two")
                    await tab.keyboard.press("Backspace")
                    deleted = await tab.locator("div").text_content()
                    assert deleted.replace("\xa0", " ") == ("one  three" if android else "one three")
                    text = await tab.evaluate(r"""async () => {
                      await navigator.clipboard.writeText('two\nwords')
                      return navigator.clipboard.readText()
                    }""")
                    assert text == ("two\r\nwords" if win else "two\nwords")
                finally:
                    server.shutdown()
        finally:
            await context.close()


FRAME_FORMATS = """(async () => {
  const c = new OffscreenCanvas(4, 4), g = c.getContext('2d', {willReadFrequently: true})
  g.fillStyle = 'rgb(200, 100, 50)'; g.fillRect(0, 0, 4, 4)
  const decoded = async type => {
    const data = await (await c.convertToBlob({type})).arrayBuffer()
    return (await new ImageDecoder({data, type}).decode()).image
  }
  const read = async frame => {
    const bytes = new Uint8Array(frame.allocationSize()); await frame.copyTo(bytes)
    const g2 = new OffscreenCanvas(4, 4).getContext('2d'); g2.drawImage(frame, 0, 0)
    return [frame.format, [...bytes.slice(0, 3)], [...g2.getImageData(1, 1, 1, 1).data]]
  }
  const policy = document.featurePolicy
  return {png: await read(await decoded('image/png')), canvas: await read(new VideoFrame(c, {timestamp: 0})),
          allowed: ['idle-detection', 'fullscreen'].map(f => policy.allowsFeature(f)),
          listed: ['idle-detection', 'fullscreen'].map(f => policy.allowedFeatures().includes(f)),
          known: policy.features().includes('idle-detection'),
          origins: policy.getAllowlistForFeature('idle-detection').length}
})()"""


@pytest.mark.skipif(
    not {"device_color_order", "policy_denied"} <= set(MANIFEST.get("features", [])), reason="needs patch 0199"
)
@pytest.mark.parametrize("platform", ["android", "macos"])
async def test_frames_and_policies_are_the_devices(api, container, page, platform):
    """Patch 0199: a phone's frames of pictures are RGBA, a desktop's BGRA, with the same colors; a feature the
    device's own browser denies stays a known one that no page is allowed."""
    env = identity(platform)
    if platform == "android":
        env.update(PHONE, policy_denied=["idle-detection"])
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, FRAME_FORMATS)
        phone = platform == "android"
        for name in ("png", "canvas"):
            layout, raw, drawn = seen[name]
            assert layout[:3] == ("RGB" if phone else "BGR"), (name, seen)
            assert raw == ([200, 100, 50] if phone else [50, 100, 200]) and drawn == [200, 100, 50, 255], (name, seen)
        assert seen["allowed"] == seen["listed"] == [not phone, True] and seen["known"], seen
        assert (seen["origins"] == 0) is phone, seen
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
