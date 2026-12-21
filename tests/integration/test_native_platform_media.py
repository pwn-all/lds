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
COLORS = {"light": {"highlight": "b3d7ffff", "canvas": "fafafaff"}, "dark": {"highlight": "3f638bff", "canvas": "202124ff"}}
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
    body = {"name": "platform-media", "environment": {"webgl": "swiftshader", **env}, "browser_build_id": builds[str(NATIVE_BUILD.resolve())]["id"]}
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
        seen = await run(sock, """(() => {
          const locales = ["chr", "kok", "lo", "qu", "ast", "haw", "uz"];
          return [Intl.DateTimeFormat.supportedLocalesOf(locales), Intl.Collator.supportedLocalesOf(locales)];
        })()""")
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
async def test_a_mac_plays_hevc_with_this_builds_ffmpeg_and_linux_keeps_its_own(api, container, tmp_path):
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
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1", "-c:v",
                    *encoder, "-tag:v", "hvc1", "-pix_fmt", "yuv420p", str(tmp_path / "hevc.mp4")], check=True)  # fmt: skip
    (tmp_path / "index.html").write_text("<!doctype html><title>lds</title><p>hevc")
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        # a Mac whose captured media answers lack HEVC (decodingInfo without --lds-media-caps' row): still supported,
        # as canPlayType says, on a host without a hardware decoder too (0058's MediaCapabilities hunk)
        h264_only = {**identity("macos"), "media_caps": {"h264": {"power_efficient": True, "hardware": True}}}
        for env, want in ((identity("macos"), True), (h264_only, True), ({}, False)):
            p, sock = await start(api, container, env)
            try:
                assert (await control.call(sock, "navigate", {"url": url}))["ok"]
                seen = await run(sock, HEVC_PROBE)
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
