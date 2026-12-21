"""LDS-patched Chromium: patch 0014 (every --lds-* switch reaches every child process from one hook, an unknown or
malformed one stops the browser before anything starts, and --lds-switches-file keeps secret values off command
lines), what was added to 0001 (the build's own Client Hints brands when the profile leaves the
key out), 0002 (CSS `(color)` follows --lds-color-depth) and 0006 ("debug_shaders" and "performance_caveat" in
--lds-webgl-identity), and 0016 (--lds-max-fps). Launched directly (a subprocess or Playwright), without LDS profiles.

Needs a build installed by native/chromium/build.sh; LDS_NATIVE_CHROME names its `chrome`. Each test skips when the
build's lds-build.json does not list its feature. Runs as a regular user (sandbox).
"""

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
from typing import Any, ClassVar

import psutil
import pytest

from tests.conftest import NATIVE_CHROME, SESSION_GPU_FLAGS, SESSION_HEADLESS_FLAGS, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> set[str]:
    try:
        return set(json.loads(lds_build_json(NATIVE).read_text())["features"])
    except (OSError, ValueError, KeyError):
        return set()


FEATURES = _features()
pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]


def needs(feature: str) -> None:
    chromium_or_skip()
    if feature not in FEATURES:
        pytest.skip(f"the build's lds-build.json has no {feature}")


def b64(doc: object) -> str:
    return base64.b64encode(json.dumps(doc).encode()).decode()


NO_ZONE_FILE = str(Path(tempfile.gettempdir()) / "lds-no-zone-file")  # absolute on every OS
# One well-formed value for every switch this build knows (content/app/lds_switches.h).
GOOD = {
    "lds-ua-metadata": b64({"platform": "Windows", "platformVersion": "15.0.0", "mobile": False}),
    "lds-platform": "Win32",
    "lds-vendor": "Google Inc.",
    "lds-locale": "de-DE",
    "lds-timezone": "Asia/Tokyo",
    "lds-hardware-concurrency": "6",
    "lds-device-memory": "0.5",
    "lds-color-depth": "30",
    "lds-udp-relay": "40000",
    "lds-webgl-caps": b64({"webgl2": True}),
    "lds-webgl-identity": b64({"renderer": "R", "unmasked_renderer": "U", "debug_shaders": True}),
    "lds-farbling-seed": "0123456789abcdef0123456789abcdef",
    "lds-screen": "1920x1080",
    "lds-viewport": "1280x720",
    "lds-color-scheme": "dark",
    "lds-forced-colors": "none",
    "lds-geolocation": "52.52,13.405,50",
    **({"lds-max-fps": "30"} if "max_fps" in FEATURES else {}),
    **({"lds-raster-arch": "arm64"} if "raster_arch" in FEATURES else {}),
    **({"lds-libm": "bionic"} if "libm_bionic" in FEATURES else {}),  # this CPU must have FMA (patch 0032)
    **({"lds-font-platform": "android"} if "font_platform" in FEATURES else {}),
    **({"lds-font-render": "portable"} if "font_render_system" in FEATURES else {}),  # win-0033
    **({"lds-noise-surfaces": "canvas,audio"} if "noise_surfaces" in FEATURES else {}),  # with the seed above
    # patch 0091: a file that is not there yet keeps the start zone (the monitor ignores an empty read)
    **({"lds-timezone-file": NO_ZONE_FILE} if "timezone_live" in FEATURES else {}),
}
FLAGS = ("lds-keep-visible", "lds-keep-focused", "lds-battery-fixed", "lds-webrtc-off", "lds-mobile",
         "lds-strip-tracking-params", "lds-webgpu-masked",
         *(f"lds-{f.replace('_', '-')}" for f in ("proxy_locked", "ipv4_only") if f in FEATURES),
         *(["lds-quic-relay"] if "quic_udp_relay" in FEATURES else []),
         *(["lds-widevine"] if "widevine_switch" in FEATURES else []),
         *(["lds-arm-default-nan"] if "default_nan" in FEATURES else []))  # fmt: skip
ALL_GOOD = [*(f"--{k}={v}" for k, v in GOOD.items()), *(f"--{f}" for f in FLAGS)]

FULL_VERSION_BAD = [("lds-ua-metadata", b64({"fullVersion": "1.0.0.0"})),
                    ("lds-ua-metadata", b64({"fullVersion": "158.0.x.1"}))]
# (switch, value or None for no "=")
BAD = [
    ("lds-ua-metadata", "%%%not-base64"),
    ("lds-ua-metadata", b64(["platform", "Windows"])),
    ("lds-ua-metadata", b64({"brands": [{"brand": "Chromium"}]})),  # no version
    ("lds-ua-metadata", b64({"mobile": "no"})),
    ("lds-ua-metadata", b64({"model": "Pixel\n9"})),  # Sec-CH-UA-Model is printable ASCII
    ("lds-platform", ""),
    ("lds-vendor", "x" * 257),
    ("lds-locale", "not a locale"),
    ("lds-timezone", "Mars/Olympus_Mons"),
    ("lds-hardware-concurrency", "0"),
    ("lds-hardware-concurrency", "six"),
    ("lds-device-memory", "-1"),
    ("lds-color-depth", "32"),  # three components: (color) is a third of it
    ("lds-udp-relay", "70000"),
    ("lds-webgl-caps", b64({"webgl2": "no"})),
    ("lds-webgl-identity", b64({"renderer": ""})),
    ("lds-webgl-identity", b64({"debug_shaders": "yes"})),
    ("lds-farbling-seed", "0123456789ABCDEF0123456789ABCDEF"),
    ("lds-screen", "1920x"),
    ("lds-viewport", "0x720"),
    ("lds-color-scheme", "no-preference"),
    ("lds-forced-colors", "yes"),
    ("lds-geolocation", "91,13.4,50"),
    ("lds-geolocation", "52.5,13.4"),
    ("lds-mobile", "1"),  # a flag takes no value
    ("lds-proxy-locked", "1"),
    ("lds-ipv4-only", "yes"),
    ("lds-quic-relay", "1"),
    ("lds-widevine", "1"),
    ("lds-arm-default-nan", "arm"),  # a flag: ARM's NaN or none
    ("lds-max-fps", "0"),
    ("lds-max-fps", "sixty"),
    ("lds-raster-arch", "arm"),  # arm64, x64-ml3 or x64-ml4
    ("lds-raster-arch", ""),
    ("lds-libm", "glibc"),  # glibc is the build's own: only bionic is a value
    ("lds-font-platform", "linux"),  # the build's own text: android, mac or win
    ("lds-font-platform", ""),
    *([("lds-font-render", "native")] if "font_render_system" in FEATURES else []),  # system or portable
    ("lds-not-a-switch", None),  # unknown to this build
    *([("lds-webgl-identity", b64({"performance_caveat": "no"}))] if "webgl_identity_caveat" in FEATURES else []),
    *([("lds-noise-surfaces", "pixels"), ("lds-noise-surfaces", "canvas,"), ("lds-noise-surfaces", "")] if "noise_surfaces" in FEATURES else []),
    # patch 0060 (ch_full_version): with the lists left to the build, a release of its major only
    *(FULL_VERSION_BAD if "ch_full_version" in FEATURES else []),
    *([("lds-timezone-file", "relative/zone")] if "timezone_live" in FEATURES else []),  # patch 0091: absolute only
]


def run_headless(*switches: str) -> subprocess.CompletedProcess[str]:
    """The build, headless, prints the DOM of a page that reports (color) and exits."""
    chromium_or_skip()
    page = "data:text/html,<p id=c></p><script>c.textContent=matchMedia('(color: 10)').matches</script>"
    with tempfile.TemporaryDirectory(prefix="lds-switch-test-") as profile:
        return subprocess.run(
            [str(NATIVE), "--headless", "--no-first-run", f"--user-data-dir={profile}", *SESSION_HEADLESS_FLAGS,
             "--dump-dom", *switches, page],
            capture_output=True, text=True, timeout=120,
        )  # fmt: skip


@pytest.mark.parametrize("name, value", BAD, ids=[f"{n}={v}"[:60] for n, v in BAD])
def test_malformed_or_unknown_switch_stops_the_browser(name: str, value: str | None):
    needs("switch_validation")
    r = run_headless(*ALL_GOOD, f"--{name}" + ("" if value is None else f"={value}"))
    assert r.returncode == 64, (r.returncode, r.stderr[-2000:])
    assert f"LDS: --{name} " in r.stderr and "the browser does not start" in r.stderr, r.stderr[-2000:]
    assert r.stdout == ""  # no page was loaded
    if value and len(value) > 3:
        assert value not in r.stderr  # values may carry a seed or captured strings: never printed


def test_every_known_switch_well_formed_starts():
    needs("switch_validation")
    r = run_headless(*ALL_GOOD)
    assert r.returncode == 0, (r.returncode, r.stderr[-2000:])
    assert '<p id="c">true</p>' in r.stdout, r.stdout  # and --lds-color-depth=30 gives (color: 10)


class _Handler(BaseHTTPRequestHandler):
    headers_seen: ClassVar[list[dict[str, str]]] = []

    def do_GET(self) -> None:
        _Handler.headers_seen.append({k.lower(): v for k, v in self.headers.items()})
        body = b"<!doctype html><title>lds</title><p>switches</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


async def evaluate(
    port: int, expression: str, *args: str, processes: bool = False, display: str | None = None,
    env: dict[str, str] | None = None,
) -> Any:  # fmt: skip
    """`expression` in a page of 127.0.0.1 (a secure context), the build launched with `args` (headed on `display` if
    given, with `env` added to the environment); with `processes`, also the command line of every process (browser,
    renderers, GPU, utility), its arguments joined by spaces (renderers rewrite their argv into one title). In a
    Windows session without a desktop it renders on SwiftShader (SESSION_GPU_FLAGS: the GPU process there loses its
    context at start now and then, a context is null then: 2 of 4 runs of the WEBGL_debug_shaders test)."""
    from playwright.async_api import async_playwright

    environment = {**os.environ, **(env or {}), **({"DISPLAY": display} if display else {})}
    if processes and sys.platform.startswith("linux"):
        # A zygote child rewrites /proc/<pid>/cmdline into the zygote's argv and environment.
        # A short environment cuts that title off, and switches at the end of it (Chromium writes
        # the title from the sorted switch map) vanish from the listing the child still received.
        environment["LDS_CMDLINE_PAD"] = "x" * 16384
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=str(NATIVE), headless=display is None, args=[*SESSION_GPU_FLAGS, *args], env=environment
        )
        try:
            page = await browser.new_page()
            _Handler.headers_seen.clear()
            await page.goto(f"http://127.0.0.1:{port}/")
            result = await page.evaluate(expression)
            if not processes:
                return result
            info = await (await browser.new_browser_cdp_session()).send("SystemInfo.getProcessInfo")
            cmdlines = []
            for p in info["processInfo"]:
                cmdlines.append(" ".join(psutil.Process(p["id"]).cmdline()).strip() + " ")
            return result, cmdlines
        finally:
            await browser.close()


@pytest.fixture
def display():
    """A private X display (Xvfb picks a free number), for the headed GPU paths headless mode does not take; on Windows
    this session's own desktop ("": headed, no DISPLAY), which a service session (0: ssh) lacks; on macOS headless (None):
    WebGL there is the Mac's own GPU (Metal), without a major performance caveat, also with no one logged in."""
    if sys.platform == "darwin":
        yield None
        return
    if sys.platform == "win32":
        import ctypes

        session = ctypes.c_ulong()
        if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)) or not session.value:
            pytest.skip("no desktop: Windows session 0")
        yield ""
        return
    if shutil.which("Xvfb") is None:
        pytest.skip("Xvfb missing")
    read, write = os.pipe()
    xvfb = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
                            pass_fds=(write,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    os.close(write)
    with os.fdopen(read) as f:
        number = f.readline().strip()
    yield f":{number}"
    xvfb.terminate()
    xvfb.wait(5)


async def test_every_lds_switch_reaches_every_child_process(port):
    """One hook (child_process_launcher.cc) instead of per-process lists: renderers, the GPU process and the network
    service get every --lds-* switch, including ones no reader there needs."""
    needs("child_switches")
    _, cmdlines = await evaluate(port, "1", *ALL_GOOD, "--site-per-process", processes=True)
    for kind in ("--type=renderer ", "--type=gpu-process ", "--utility-sub-type=network.mojom.NetworkService "):
        assert any(kind in c for c in cmdlines), (kind, cmdlines)
    for c in cmdlines:
        assert [s for s in ALL_GOOD if f" {s} " not in c] == [], c[:200]


CH = """async () => { const d = navigator.userAgentData;
  const h = await d.getHighEntropyValues(['fullVersionList', 'uaFullVersion', 'platformVersion']);
  return {brands: d.brands, platform: d.platform, fullVersionList: h.fullVersionList,
          uaFullVersion: h.uaFullVersion, platformVersion: h.platformVersion}; }"""


async def test_client_hints_without_brand_lists_are_the_builds(port):
    """--lds-ua-metadata without the brands, full version list or full version key (absent or null) gives the build's
    own: its GREASE entry and order (Chromium 157: "Not-A.Brand";v="99"), in JavaScript and in Sec-CH-UA. An explicit
    empty list or "" stays empty: the Device Lab gives an identity of another engine (a Safari UA) no brands."""
    needs("ch_build_grease")
    stock = await evaluate(port, CH)
    stock_header = _Handler.headers_seen[0]["sec-ch-ua"]
    grease = [b for b in stock["brands"] if b["brand"] != "Chromium"]
    assert len(grease) == 1 and grease[0]["brand"].startswith("Not"), stock["brands"]
    platform = {"platform": "Windows", "platformVersion": "15.0.0", "architecture": "x86", "bitness": "64",
                "model": "", "mobile": False}  # fmt: skip
    for meta in (platform, {**platform, "brands": None, "fullVersionList": None, "fullVersion": None}):
        res = await evaluate(port, CH, "--lds-ua-metadata=" + b64(meta))
        assert _Handler.headers_seen[0]["sec-ch-ua"] == stock_header
        assert {k: res[k] for k in ("brands", "fullVersionList", "uaFullVersion")} == {
            k: stock[k] for k in ("brands", "fullVersionList", "uaFullVersion")
        }, meta
        assert (res["platform"], res["platformVersion"]) == ("Windows", "15.0.0")  # the switch is in effect
    empty = await evaluate(port, CH, "--lds-ua-metadata=" + b64({**platform, "brands": [], "fullVersionList": [],
                                                                  "fullVersion": ""}))  # fmt: skip
    assert {k: empty[k] for k in ("brands", "fullVersionList", "uaFullVersion")} == {
        "brands": [], "fullVersionList": [], "uaFullVersion": ""
    }, empty  # fmt: skip
    assert "Chromium" not in _Handler.headers_seen[0].get("sec-ch-ua", ""), _Handler.headers_seen[0]
    given = [{"brand": "Chromium", "version": "157"}, {"brand": "Not_A Brand", "version": "24"}]
    res = await evaluate(port, CH, "--lds-ua-metadata=" + b64({**platform, "brands": given}))
    assert res["brands"] == given and res["fullVersionList"] == stock["fullVersionList"]  # given lists stay as given


async def test_a_brand_with_the_builds_lists_is_a_branded_builds_lists(port):
    """Patch 0060 (ch_brand): "brand" with the lists left to the build gives what Google Chrome of this version sends,
    its brand, Chromium and the build's GREASE entry, in JavaScript and in Sec-CH-UA; given lists stay as given."""
    needs("ch_brand")
    stock = await evaluate(port, CH)
    res = await evaluate(port, CH, "--lds-ua-metadata=" + b64({"brand": "Google Chrome"}))
    header = _Handler.headers_seen[0]["sec-ch-ua"]
    major = next(b["version"] for b in stock["brands"] if b["brand"] == "Chromium")
    full = next(b["version"] for b in stock["fullVersionList"] if b["brand"] == "Chromium")
    assert sorted(map(str, res["brands"])) == sorted(map(str, [*stock["brands"], {"brand": "Google Chrome",
                                                                                 "version": major}])), res  # fmt: skip
    assert {"brand": "Google Chrome", "version": full} in res["fullVersionList"], res
    assert len(res["fullVersionList"]) == 3 and res["uaFullVersion"] == stock["uaFullVersion"], res
    assert f'"Google Chrome";v="{major}"' in header and f'"Chromium";v="{major}"' in header, header
    given = [{"brand": "Chromium", "version": major}]
    res = await evaluate(port, CH, "--lds-ua-metadata=" + b64({"brand": "Google Chrome", "brands": given}))
    assert res["brands"] == given, res


async def test_a_full_version_of_the_builds_major_is_the_lists_full_version(port):
    """Patch 0060 (ch_full_version, ua_hints-1): "fullVersion" with the lists left to the build is the full version of
    the build's lists (Google Chrome's and Chromium's entries, the GREASE entry as stock) and uaFullVersion; given
    lists keep any fullVersion as before."""
    needs("ch_full_version")
    stock = await evaluate(port, CH)
    full = stock["uaFullVersion"].rsplit(".", 1)[0] + ".999"
    res = await evaluate(port, CH, "--lds-ua-metadata=" + b64({"brand": "Google Chrome", "fullVersion": full}))
    versions = {b["brand"]: b["version"] for b in res["fullVersionList"]}
    assert versions["Google Chrome"] == versions["Chromium"] == res["uaFullVersion"] == full, res
    grease = [b for b in stock["fullVersionList"] if b["brand"] != "Chromium"]
    assert all(b in res["fullVersionList"] for b in grease), res  # the GREASE entry stays the major's
    res = await evaluate(port, CH, "--lds-ua-metadata=" + b64({"fullVersion": full}))  # the build's own Chromium list
    assert [b["version"] for b in res["fullVersionList"] if b["brand"] == "Chromium"] == [full], res


COLOR = """() => ({depth: screen.colorDepth, c8: matchMedia('(color: 8)').matches,
  c10: matchMedia('(color: 10)').matches, min10: matchMedia('(min-color: 10)').matches,
  colour: matchMedia('(color)').matches, mono: matchMedia('(monochrome: 0)').matches})"""


async def test_css_color_follows_color_depth(port):
    needs("color_media")
    host = await evaluate(port, COLOR)
    assert host["colour"] and host["mono"], host
    deep = await evaluate(port, COLOR, "--lds-color-depth=30")
    assert deep == {"depth": 30, "c8": False, "c10": True, "min10": True, "colour": True, "mono": True}, deep
    flat = await evaluate(port, COLOR, "--lds-color-depth=24")
    assert flat == {"depth": 24, "c8": True, "c10": False, "min10": False, "colour": True, "mono": True}, flat


SHADERS = """() => ['webgl', 'webgl2'].map(t => {
  const gl = document.createElement('canvas').getContext(t);
  if (!gl) return null;
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  const dbg = gl.getExtension('WEBGL_debug_shaders');
  let source = null;
  if (dbg) { const s = gl.createShader(gl.VERTEX_SHADER); gl.shaderSource(s, 'void main() { gl_Position = vec4(0.0); }');
             gl.compileShader(s); source = dbg.getTranslatedShaderSource(s); }
  return {listed: gl.getSupportedExtensions().includes('WEBGL_debug_shaders'), source: !!source,
          renderer: info && gl.getParameter(info.UNMASKED_RENDERER_WEBGL)};
})"""


async def test_debug_shaders_key_keeps_webgl_debug_shaders(port):
    """A host-class GPU string (R5's generalised bucket) keeps WEBGL_debug_shaders: its translated shaders name the
    host's backend class, as the string does. Without the key an unmasked renderer still drops the extension."""
    needs("webgl_identity_debug_shaders")
    host = await evaluate(port, SHADERS)
    if not any(h and h["listed"] for h in host):
        pytest.skip(f"no WEBGL_debug_shaders on this host: {host}")
    identity = {"vendor": "WebKit", "renderer": "WebKit WebGL", "unmasked_vendor": "Google Inc. (Google)",
                "unmasked_renderer": "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device), SwiftShader driver)"}  # fmt: skip
    without = await evaluate(port, SHADERS, "--lds-webgl-identity=" + b64(identity))
    kept = await evaluate(port, SHADERS, "--lds-webgl-identity=" + b64({**identity, "debug_shaders": True}))
    off = await evaluate(port, SHADERS, "--lds-webgl-identity=" + b64({**identity, "debug_shaders": False}))
    for h, w, k, o in zip(host, without, kept, off, strict=True):
        if h is None:
            continue
        assert w == o == {"listed": False, "source": False, "renderer": identity["unmasked_renderer"]}, (w, o)
        assert k == {"listed": True, "source": True, "renderer": identity["unmasked_renderer"]}, k


CAVEAT = """() => ['webgl', 'webgl2'].map(t => {
  const c = document.createElement('canvas'); let message = null;
  c.addEventListener('webglcontextcreationerror', e => { message = e.statusMessage; });
  const gl = c.getContext(t, {failIfMajorPerformanceCaveat: true});
  const info = gl && gl.getExtension('WEBGL_debug_renderer_info');
  return {created: !!gl, message, renderer: info && gl.getParameter(info.UNMASKED_RENDERER_WEBGL)};
})"""
NVIDIA = {"unmasked_vendor": "Google Inc. (NVIDIA)",
          "unmasked_renderer": "ANGLE (NVIDIA, NVIDIA GeForce GTX 1080 (0x00001B80) Direct3D11 vs_5_0 ps_5_0, D3D11)"}  # fmt: skip


async def test_performance_caveat_follows_the_identity(port, display):
    """On Chromium's own software WebGL (a host without a GPU, --enable-unsafe-swiftshader, headed) a context asked
    with failIfMajorPerformanceCaveat fails, and the error text names the identity's strings, not SwiftShader;
    "performance_caveat": false (a hardware identity) creates it, as that GPU would."""
    needs("webgl_identity_caveat")
    stock = await evaluate(port, CAVEAT, "--enable-unsafe-swiftshader", display=display)
    if any(c["created"] for c in stock):
        pytest.skip(f"WebGL here has no major performance caveat (a hardware GPU?): {stock}")
    assert all("SwiftShader" in c["message"] for c in stock), stock
    named = await evaluate(port, CAVEAT, "--enable-unsafe-swiftshader", "--lds-webgl-identity=" + b64(NVIDIA),
                           display=display)  # fmt: skip
    for c in named:
        assert not c["created"] and NVIDIA["unmasked_renderer"] in c["message"], c
        assert "SwiftShader" not in c["message"] and "Subzero" not in c["message"], c
    hardware = await evaluate(port, CAVEAT, "--enable-unsafe-swiftshader",
                              "--lds-webgl-identity=" + b64({**NVIDIA, "performance_caveat": False}), display=display)  # fmt: skip
    assert hardware == [{"created": True, "message": None, "renderer": NVIDIA["unmasked_renderer"]}] * 2, hardware


RAF = """() => new Promise(done => { const t = [];
  const frame = ts => { t.push(ts); if (t.length < 31) requestAnimationFrame(frame);
    else { const d = t.slice(1).map((x, i) => x - t[i]).sort((a, b) => a - b); done(d[d.length >> 1]); } };
  requestAnimationFrame(frame); })"""


async def test_max_fps_only_lowers_the_frame_rate(port):
    """--lds-max-fps=10 spaces animation frames 100 ms apart (median of 30); a limit above the host's rate changes
    nothing: the rate is never raised."""
    needs("max_fps")
    stock = await evaluate(port, RAF)
    low = await evaluate(port, RAF, "--lds-max-fps=10")
    high = await evaluate(port, RAF, "--lds-max-fps=1000")
    assert stock < 50, stock
    assert 95 <= low <= 210, low  # a late frame can skip one tick, never come sooner
    assert high >= 0.9 * stock, (high, stock)


SEED = "00112233445566778899aabbccddeeff"
FILE_SWITCHES = {
    "lds-ua-metadata": b64({"platform": "Windows", "platformVersion": "15.0.0", "mobile": False}),
    "lds-webgl-identity": b64({**NVIDIA, "performance_caveat": False}),
    "lds-webgl-caps": b64({"limits": {"MAX_TEXTURE_SIZE": 4096}}),
    "lds-farbling-seed": SEED,
    "lds-geolocation": "52.52,13.405,50",
}
FROM_FILE = """() => { const gl = document.createElement('canvas').getContext('webgl');
  const strict = document.createElement('canvas').getContext('webgl', {failIfMajorPerformanceCaveat: true});
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  return {platform: navigator.userAgentData.platform, renderer: gl.getParameter(info.UNMASKED_RENDERER_WEBGL),
          textures: gl.getParameter(gl.MAX_TEXTURE_SIZE), strict: !!strict}; }"""


def switches_file(directory: Path, doc: object, mode: int = 0o600) -> Path:
    path = directory / "switches.json"
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    path.chmod(mode)
    if sys.platform == "win32" and mode & 0o044:  # chmod sets no ACL there: Users may read it
        subprocess.run(["icacls", str(path), "/grant", "*S-1-5-32-545:R"], check=True, capture_output=True)
    return path


async def test_switches_file_values_act_everywhere_and_show_on_no_command_line(port, display, tmp_path):
    """The seed, GPU identity and caps, UA metadata and geolocation come from a 0600 file: the browser (Client
    Hints), the renderer (WebGL strings, limits) and the GPU process (no performance caveat on SwiftShader) apply them,
    and no process's /proc/<pid>/cmdline, which every local user can read, shows a value; children do not get the
    file's path either."""
    needs("switches_file")
    path = switches_file(tmp_path, FILE_SWITCHES)
    res, cmdlines = await evaluate(port, FROM_FILE, "--enable-unsafe-swiftshader", f"--lds-switches-file={path}",
                                   "--site-per-process", processes=True, display=display)  # fmt: skip
    assert res == {"platform": "Windows", "renderer": NVIDIA["unmasked_renderer"], "textures": 4096, "strict": True}
    for kind in ("--type=renderer ", "--type=gpu-process ", "--utility-sub-type=network.mojom.NetworkService "):
        assert any(kind in c for c in cmdlines), (kind, cmdlines)
    for c in cmdlines:
        assert not [n for n, v in FILE_SWITCHES.items() if v in c or f"--{n}" in c], c[:300]
        assert ("--lds-switches-file" in c) == (" --type=" not in c), c[:300]  # the browser's own only


async def test_switches_file_of_several_parts_acts_everywhere(port, display, tmp_path):
    """A file above one environment part (32000 bytes, the Windows limit of one variable) reaches the children in
    parts (patch 0014): a file of exactly 100 KiB, the most it reads, JSON whitespace first, so every value lies in
    the fourth and last part."""
    needs("switches_file")
    doc = json.dumps(FILE_SWITCHES)[1:]
    path = switches_file(tmp_path, "{" + " " * (100 * 1024 - 1 - len(doc)) + doc)
    assert path.stat().st_size == 100 * 1024 and path.read_text().index('"lds-') > 3 * 32000
    res = await evaluate(port, FROM_FILE, "--enable-unsafe-swiftshader", f"--lds-switches-file={path}",
                         "--site-per-process", display=display)  # fmt: skip
    assert res == {"platform": "Windows", "renderer": NVIDIA["unmasked_renderer"], "textures": 4096, "strict": True}


@pytest.mark.parametrize("case", ["world-readable", "not-json", "not-a-file-switch", "also-on-command-line",
                                  "not-a-string", "missing", "malformed-value", "above-100-kib"])  # fmt: skip
def test_unusable_switches_file_stops_the_browser(case: str, tmp_path):
    needs("switches_file")
    doc: object = {"lds-farbling-seed": SEED}
    extra: list[str] = []
    mode = 0o600
    if case == "world-readable":
        mode = 0o644
    elif case == "not-json":
        doc = "lds-farbling-seed=" + SEED
    elif case == "not-a-file-switch":
        doc = {"lds-platform": "Win32"}  # only values that need hiding go there
    elif case == "also-on-command-line":
        extra = [f"--lds-farbling-seed={SEED}"]
    elif case == "not-a-string":
        doc = {"lds-farbling-seed": 7}
    elif case == "malformed-value":
        doc = {"lds-farbling-seed": SEED.upper()}
    elif case == "above-100-kib":
        doc = "{" + " " * (100 * 1024) + json.dumps(doc)[1:]
    path = switches_file(tmp_path, doc, mode)
    if case == "missing":
        path.unlink()
    r = run_headless(f"--lds-switches-file={path}", *extra)
    assert r.returncode == 64, (r.returncode, r.stderr[-2000:])
    switch = "--lds-farbling-seed " if case == "malformed-value" else "--lds-switches-file "
    assert f"LDS: {switch}" in r.stderr and "the browser does not start" in r.stderr, r.stderr[-2000:]
    assert SEED not in r.stderr and SEED.upper() not in r.stderr


async def test_inherited_switches_variable_without_a_file_is_ignored(port):
    """The environment variable that carries the file's switches to the children counts only when this browser set it
    from its own --lds-switches-file: one inherited from the parent changes nothing."""
    needs("switches_file")
    meta = b64({"platform": "Chrome OS", "platformVersion": "15.0.0", "mobile": False})  # no host LDS runs on
    env = {"LDS_CHROMIUM_SWITCHES": json.dumps({"lds-ua-metadata": meta})}
    host = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")
    assert await evaluate(port, "navigator.userAgentData.platform", env=env) == host
