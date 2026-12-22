"""LDS-patched Chromium built with args.gn enable_widevine = true (manifest feature widevine) and patch
0030 (feature widevine_switch). The build carries no CDM: Chromium's component updater downloads Google's Widevine CDM
into the profile (user data WidevineCdm/), and on Linux the browser loads it at its next start through the hint file
there. Patch 0030 lets both happen only with --lds-widevine: without it no update check names the CDM, a CDM left in
the profile does not load, and every other component still updates (the stock --disable-component-update, wave 1's
rule, stopped them all). LDS passes it to every profile of such a build (the component, as in Chrome) and blocks
protected content by Chrome's own pref unless environment.enable_widevine is true. Launched directly with Playwright, and as LDS
profiles (the arguments the backend computes).

Needs a build installed by native/chromium/build.sh; LDS_NATIVE_CHROME names its `chrome`. The tests skip when the
build's lds-build.json does not list widevine and widevine_switch. The slow test downloads the CDM from Google's update
server.
"""

import asyncio
import json
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil
import pytest

from lds.runtime import control
from tests.integration.test_native_network import serve
from tests.integration.test_native_switches import FEATURES, NATIVE, needs

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

HINT = Path("WidevineCdm/latest-component-updated-widevine-cdm")  # Linux's: the zygote preloads the CDM it names
CDM_FILE = {
    "win32": r"WidevineCdm/[\d.]+/_platform_specific/win_x64/widevinecdm\.dll",
    "darwin": r"WidevineCdm/[\d.]+/_platform_specific/mac_(x64|arm64)/libwidevinecdm\.dylib",
}.get(sys.platform, r"WidevineCdm/[\d.]+/_platform_specific/linux_x64/libwidevinecdm\.so")


def cdm_installed(user_data: Path) -> bool:
    """The component installed the CDM: its hint file on Linux, its library elsewhere."""
    if sys.platform.startswith("linux"):
        return (user_data / HINT).exists()
    files = (p.relative_to(user_data).as_posix() for p in (user_data / "WidevineCdm").rglob("*"))
    return any(re.fullmatch(CDM_FILE, f) for f in files)


WIDEVINE_APP = b"oimompecagnajdejgnnjijobebaeigek"  # the Widevine CDM component's id in update checks
NO_KEY_SYSTEM = "NotSupportedError: Unsupported keySystem or supportedConfigurations."
PDF_PLUGINS = ["PDF Viewer", "Chrome PDF Viewer", "Chromium PDF Viewer", "Microsoft Edge PDF Viewer",
               "WebKit built-in PDF"]  # fmt: skip
PROBE = """async () => {
  const cfg = [{initDataTypes: ['cenc'], videoCapabilities: [{contentType: 'video/mp4; codecs="avc1.42E01E"'}]}];
  const r = {plugins: Array.from(navigator.plugins, p => p.name)};
  for (const k of ['com.widevine.alpha', 'org.w3.clearkey']) {
    try { await navigator.requestMediaKeySystemAccess(k, cfg); r[k] = 'ok'; }
    catch (e) { r[k] = `${e.name}: ${e.message}`; }
  }
  if (r['com.widevine.alpha'] === 'ok') {  // the CDM answers a PSSH box (Widevine system id) with a license request
    const keys = await (await navigator.requestMediaKeySystemAccess('com.widevine.alpha', cfg)).createMediaKeys();
    const s = keys.createSession();
    const message = new Promise(ok => s.addEventListener('message', e => ok(e.messageType)));
    const kid = [0x12, 0x10, ...Array.from({length: 16}, (_, i) => i + 1)];
    await s.generateRequest('cenc', new Uint8Array([0, 0, 0, 32 + kid.length, 0x70, 0x73, 0x73, 0x68, 0, 0, 0, 0,
      0xed, 0xef, 0x8b, 0xa9, 0x79, 0xd6, 0x4a, 0xce, 0xa3, 0xc8, 0x27, 0xdc, 0xd5, 0x1d, 0x21, 0xed,
      0, 0, 0, kid.length, ...kid]));
    r.message = await message;
  }
  return r;
}"""


def apps(bodies: list[bytes]) -> set[str]:
    """The component ids the update checks name (update protocol 4: {"request": {"apps": [{"appid": ...}]}})."""
    return {a["appid"] for b in bodies for a in json.loads(b)["request"]["apps"]}


def update_server() -> tuple[ThreadingHTTPServer, list[bytes]]:
    """A stand-in for Google's update server that records the bodies of the update checks it gets."""
    bodies: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            bodies.append(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, bodies


async def run(user_data: Path, *, widevine: bool, updater: str = "", seconds: float = 0) -> dict[str, Any]:
    """Opens a local page in the build (headless) with what LDS passes for environment.enable_widevine (--lds-widevine,
    never --disable-component-update) and returns PROBE's result. Keeps the browser open `seconds` more, or until the
    CDM's hint file appears (`updater` empty and no hint file yet)."""
    from playwright.async_api import async_playwright

    page = serve("page")
    try:
        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(
                str(user_data), executable_path=str(NATIVE), headless=True,
                # stock: the first update check 2 s after start instead of 60 s, to `updater` if set; downloads by
                # the network stack, as LDS has them (never BITS on Windows)
                args=[f"--component-updater=initial-delay=2,disable-background-downloads"
                      f"{',url-source=' + updater if updater else ''}",
                      *(["--lds-widevine"] if widevine else [])],
                ignore_default_args=["--disable-component-update"],  # Playwright's; LDS passes it for neither state
            )  # fmt: skip
            try:
                tab = await context.new_page()
                await tab.goto(f"http://127.0.0.1:{page.server_port}/")
                result = await tab.evaluate(PROBE)
                end = time.monotonic() + seconds
                while time.monotonic() < end and (updater or not cdm_installed(user_data)):
                    await asyncio.sleep(0.5)
                return result
            finally:
                await context.close()
    finally:
        page.shutdown()


def needs_gate() -> None:
    needs("widevine")
    needs("widevine_switch")


async def test_widevine_off_asks_for_every_component_but_the_cdm(tmp_path):
    """Without --lds-widevine the update check names every component the build registers but the CDM, which a build
    without Widevine never registers either (with the switch, the same build asks for exactly one component more: the
    CDM); no WidevineCdm/, and the page gets what a build without Widevine gives."""
    needs_gate()
    server, bodies = update_server()
    url = f"http://127.0.0.1:{server.server_port}/u"
    try:
        on = await run(tmp_path / "on", widevine=True, updater=url, seconds=10)
        with_cdm, bodies[:] = apps(bodies), []
        off = await run(tmp_path / "off", widevine=False, updater=url, seconds=10)
        without = apps(bodies)
    finally:
        server.shutdown()
    assert WIDEVINE_APP.decode() in with_cdm, with_cdm  # control: the updater asks for the CDM with the switch
    assert len(without) > 5 and with_cdm - without == {WIDEVINE_APP.decode()} and without <= with_cdm, without
    assert not (tmp_path / "off" / "WidevineCdm").exists()
    for r in (on, off):  # no CDM yet in either: it loads only at the next start
        assert r == {"plugins": PDF_PLUGINS, "com.widevine.alpha": NO_KEY_SYSTEM, "org.w3.clearkey": "ok"}, r


@pytest.mark.slow
async def test_widevine_on_downloads_the_cdm_loads_it_and_off_leaves_it_unloaded(tmp_path):
    """From Google's update server (skips without it): the first start with --lds-widevine installs the CDM and writes
    the hint file, the second loads it, and the CDM answers a PSSH box with a license request. The same profile
    without the switch keeps the CDM and its hint file on disk but does not load it, nor ask the update service for
    it; with the switch again it loads at once, from the files already there (the update service here answers 503)."""
    needs_gate()
    try:
        socket.create_connection(("update.googleapis.com", 443), timeout=5).close()
    except OSError as e:
        pytest.skip(f"update.googleapis.com is not reachable: {e}")
    ud = tmp_path / "ud"
    await run(ud, widevine=True, seconds=300)
    assert cdm_installed(ud), "no Widevine CDM after 300 s"
    loaded = {"plugins": PDF_PLUGINS, "com.widevine.alpha": "ok", "org.w3.clearkey": "ok", "message": "license-request"}
    assert await run(ud, widevine=True) == loaded
    files = sorted(p.relative_to(ud).as_posix() for p in (ud / "WidevineCdm").rglob("*"))
    assert any(re.fullmatch(CDM_FILE, f) for f in files)
    server, bodies = update_server()
    try:
        off = await run(ud, widevine=False, updater=f"http://127.0.0.1:{server.server_port}/u", seconds=10)
        assert bodies and WIDEVINE_APP.decode() not in apps(bodies)  # other components, not the CDM
        bodies.clear()
        again = await run(ud, widevine=True, updater=f"http://127.0.0.1:{server.server_port}/u", seconds=0)
    finally:
        server.shutdown()
    assert off == {"plugins": PDF_PLUGINS, "com.widevine.alpha": NO_KEY_SYSTEM, "org.w3.clearkey": "ok"}, off
    assert sorted(p.relative_to(ud).as_posix() for p in (ud / "WidevineCdm").rglob("*")) == files  # kept as it was
    assert again == loaded, again
    if "widevine_audio" in FEATURES:
        await check_platform_keys(ud, True)


# ---- as LDS profiles: the backend's own arguments and its WidevineCdm/ rule ----------------------------------------


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


async def lds_profile(api, container, widevine: bool) -> tuple[dict, list[str], Path]:
    """A profile on the build with environment.enable_widevine and background networking on (component updates
    allowed), started by LDS with a WidevineCdm/ left from an earlier run (no hint file): (profile, browser argv,
    user data)."""
    builds = {b["path"]: b["id"] for b in (await api.get("/browser-builds")).json()}
    body = {"name": f"widevine {widevine}", "browser_build_id": builds[str(NATIVE.resolve())],
            "environment": {"enable_widevine": widevine, "disable_background_networking": False}}  # fmt: skip
    r = await api.post("/profiles", json=body)
    assert r.status_code in (200, 201), r.text
    p = r.json()
    user_data = container.profiles.paths(p["id"]).user_data
    (user_data / "WidevineCdm").mkdir(parents=True)
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["status"] == "RUNNING", r.text
    pid = (await api.get(f"/profiles/{p['id']}/runtime")).json()["browser_pid"]
    return p, psutil.Process(pid).cmdline(), user_data


async def lds_probe(container, profile_id: str) -> dict[str, Any]:
    page = serve("page")
    try:
        sock = container.browsers.socket_path(profile_id)
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{page.server_port}/"}))["ok"]
        return await control.call(sock, "evaluate", {"expression": f"({PROBE})()"})
    finally:
        page.shutdown()


@pytest.mark.parametrize("widevine", [False, True])
async def test_lds_profile_keeps_the_component_and_blocks_protected_content_unless_allowed(api, container, widevine):
    """Blocked (False, as None) is Chrome's own pref; the component stays as in Chrome, either way."""
    needs_gate()
    p, argv, user_data = await lds_profile(api, container, widevine)
    want = "NATIVE (LDS patch)" if widevine else "NATIVE"
    assert p["compatibility"]["params"]["enable_widevine"] == want, p["compatibility"]["params"]
    assert "--lds-widevine" in argv and "--disable-component-update" not in argv, argv
    assert (user_data / "WidevineCdm").is_dir()
    prefs = json.loads((user_data / "Default" / "Preferences").read_text())
    assert prefs["webkit"]["webprefs"]["encrypted_media_enabled"] is widevine
    r = await lds_probe(container, p["id"])  # allowed: no CDM before the updater's first download either
    assert r == {"plugins": PDF_PLUGINS, "com.widevine.alpha": NO_KEY_SYSTEM, "org.w3.clearkey": "ok"}, r


PLATFORM_KEYS = """async () => {
  const query = async (changes, name='com.widevine.alpha') => {
    const config = {videoCapabilities:[{contentType:'video/mp4; codecs="avc1.42E01E"',robustness:'SW_SECURE_CRYPTO'}],...changes}
    try {
      const access = await navigator.requestMediaKeySystemAccess(name,[config])
      const selected = access.getConfiguration()
      await access.createMediaKeys()
      return [selected.distinctiveIdentifier,selected.persistentState]
    } catch(e) {return e.name}
  }
  return [await query({}),await query({distinctiveIdentifier:'required'}),
    await query({videoCapabilities:[{contentType:'video/mp4; codecs="avc1.42E01E"',robustness:'HW_SECURE_ALL'}]}),
    await query({sessionTypes:['persistent-license']}),
    await query({videoCapabilities:[],audioCapabilities:[{contentType:'audio/webm; codecs="vorbis"'}]}),
    await query({},'com.microsoft.playready.recommendation'),await query({persistentState:'not-allowed'})]
}"""


async def check_platform_keys(user_data, installed):
    """Only a loaded CDM can accept playback. A Linux software CDM has no hardware or persistent license service."""
    from playwright.async_api import async_playwright

    origin, child = serve("top"), serve("child")
    try:
        async with async_playwright() as pw:
            for platform in ("android", "mac", "win"):
                args = [f"--lds-api-platform={platform}"]
                if installed:
                    args.append("--lds-widevine")
                context = await pw.chromium.launch_persistent_context(
                    str(user_data), executable_path=str(NATIVE), headless=True, args=args
                )
                try:
                    page = await context.new_page()
                    await page.goto(f"http://127.0.0.1:{origin.server_port}/")
                    denied = "NotSupportedError"
                    allowed = ["not-allowed", "not-allowed"]
                    expected = [denied] * 7
                    if installed:
                        expected[0] = ["not-allowed", "required"] if platform == "android" else allowed
                        if platform != "android":
                            expected[6] = allowed
                            expected[4] = allowed
                    assert await page.evaluate(PLATFORM_KEYS) == expected
                    await page.evaluate(
                        """src => new Promise(resolve=>{
                      const f = document.createElement('iframe')
                      f.allow = 'encrypted-media *'
                      f.onload = ()=>resolve()
                      f.src = src
                      document.body.appendChild(f)
                    })""",
                        f"http://127.0.0.1:{child.server_port}/",
                    )
                    assert (await page.frames[-1].evaluate(PLATFORM_KEYS))[1] == denied
                finally:
                    await context.close()
    finally:
        child.shutdown()
        origin.shutdown()


async def test_platforms_without_a_module(tmp_path):
    needs("widevine_audio")
    await check_platform_keys(tmp_path, False)
