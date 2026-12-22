"""The web API set of the platform a profile presents and what those APIs answer where this Linux build
has no service (patch 0040) in the LDS Chromium build, through real profiles: the launch passes the stock
--enable/--disable-blink-features of the build's lds-build.json table and --lds-api-platform, no DevTools Emulation
command and no script. Calls that open a sheet, picker or chooser run with a user gesture (CDP userGesture), as a
person's click would; afterwards the renderer must still answer (a missing service would have ended it). A Device Lab
session of an Android device captured with collector 1.2.0 (synthetic values) is checked against the plan. Needs a
build installed by native/chromium/build.sh with patch 0040 (LDS_NATIVE_CHROME selects it); runs as a regular user."""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lds.devicelab.resolve import PLATFORM_APIS
from lds.runtime import control
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import PATCHED
from tests.conftest import NATIVE_CHROME, SESSION_HEADLESS_FLAGS, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"


def _manifest() -> dict[str, Any]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())  # type: ignore[no-any-return]
    except (OSError, ValueError):
        return {}


MANIFEST = _manifest()
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        "api_platform" not in MANIFEST.get("features", []) or "blink_features" not in MANIFEST,
        reason="no LDS Chromium build with patch 0040 (api_platform) and a blink_features table",
    ),
]

UA = {
    "android": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile "
    "Safari/537.36",
    "macos": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/{major}.0.0.0 Safari/537.36",
    "windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
    "Safari/537.36",
    "linux": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
    "Safari/537.36",
}
HINTS = {
    "android": {"platform": "Android", "platform_version": "17.0.0", "mobile": True, "model": "Pixel 9a"},
    "macos": {"platform": "macOS", "platform_version": "26.7.3", "architecture": "arm", "bitness": "64"},
    "windows": {"platform": "Windows", "platform_version": "19.0.0", "architecture": "x86", "bitness": "64"},
    "linux": {"platform": "Linux", "architecture": "x86", "bitness": "64"},
}

# the capture page's probes (capture/src/core/collect/capabilities.ts), in one expression
PROBE = """(async () => {
  const n = navigator, w = window, has = (o, k) => typeof o === 'object' && o !== null && k in o
  const proto = (name) => w[name]?.prototype
  const fail = (e) => (e instanceof Error ? `${e.name}: ${e.message}` : String(e))
  const apis = {
    bluetooth: 'bluetooth' in n, hid: 'hid' in n, local_font_access: 'queryLocalFonts' in w, web_share: 'share' in n,
    contacts: 'contacts' in n, web_nfc: typeof w.NDEFReader !== 'undefined', digital_goods: 'getDigitalGoodsService' in w,
    barcode_detector: typeof w.BarcodeDetector !== 'undefined', eye_dropper: typeof w.EyeDropper !== 'undefined',
    document_pip: 'documentPictureInPicture' in w, compute_pressure: typeof w.PressureObserver !== 'undefined',
    get_display_media: has(n.mediaDevices, 'getDisplayMedia'),
    capture_controller: typeof w.CaptureController !== 'undefined',
    capture_handle: has(n.mediaDevices, 'setCaptureHandleConfig'), region_capture: typeof w.CropTarget !== 'undefined',
    element_capture: typeof w.RestrictionTarget !== 'undefined', content_index: typeof w.ContentIndex !== 'undefined',
    file_system_observer: typeof w.FileSystemObserver !== 'undefined',
    language_model: typeof w.LanguageModel !== 'undefined', summarizer: typeof w.Summarizer !== 'undefined',
    translator: typeof w.Translator !== 'undefined', sink_id: has(proto('HTMLMediaElement'), 'setSinkId'),
    media_capture: has(proto('HTMLInputElement'), 'capture'), register_protocol_handler: 'registerProtocolHandler' in n,
    downlink_max: has(proto('NetworkInformation'), 'downlinkMax'),
    notification_image: has(proto('Notification'), 'image'), orientation_event: 'onorientationchange' in w,
    aria_notify: has(proto('Element'), 'ariaNotify'), aria_actions: has(proto('Element'), 'ariaActionsElements'),
    accent_color: CSS.supports('color', 'AccentColor'),
    speech_phrases: typeof w.SpeechRecognitionPhrase !== 'undefined',
  }
  const perm = (name) => navigator.permissions.query({ name })
    .then((s) => s.state, (e) => (e instanceof TypeError ? 'TypeError' : fail(e)))
  const answers = {
    'bluetooth.availability': n.bluetooth ? await n.bluetooth.getAvailability().catch(fail) : null,
    'contacts.properties': n.contacts?.getProperties ? await n.contacts.getProperties().catch(fail) : null,
    digital_goods: typeof w.getDigitalGoodsService === 'function'
      ? await w.getDigitalGoodsService('https://play.google.com/billing').then(() => 'resolved', fail) : null,
  }
  for (const p of ['nfc', 'keyboard-lock', 'pointer-lock', 'local-fonts']) answers[`permission.${p}`] = await perm(p)
  return { apis, answers }
})()"""
TIMED = """(async () => { const t0 = performance.now(); try { await (EXPR); return ['resolved'] }
  catch (e) { return [e.name, e.message, Math.round(performance.now() - t0)] } })()"""
SHARE = "navigator.share({text: 'x'})"
TWO_SHARES = """Promise.all([navigator.share({text: 'a'}).catch((e) => e.name),
                             navigator.share({text: 'b'}).catch((e) => e.name)])"""
LONG_SHARE = "navigator.share({text: 'x'.repeat(130 * 1024)})"  # Android's limit is 120 KiB, Linux's 1 MiB
CONTACTS = "navigator.contacts.select(['name', 'email'], {multiple: true}).then((c) => JSON.stringify(c))"
BLUETOOTH = "navigator.bluetooth.requestDevice({acceptAllDevices: true})"
NFC = "new NDEFReader().scan()"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<!doctype html><title>lds</title><p>api platform</p>"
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
    settings.chromium_path = NATIVE
    return settings


def environment(os_name: str) -> dict[str, Any]:
    major = MANIFEST["chromium_version"].split(".")[0]
    return {"user_agent": UA[os_name].format(major=major), "client_hints": HINTS[os_name],
            "mobile": os_name == "android"}  # fmt: skip


def expected(os_name: str) -> dict[str, bool]:
    """The plan's prediction (resolve.PLATFORM_APIS over emulation.api_set): the browser must show exactly it."""
    env = BrowserEnvironmentConfig.model_validate(environment(os_name))
    on = emulation.api_set(
        env, MANIFEST["blink_features"], frozenset(MANIFEST["features"]), emulation.build_api_key(MANIFEST)
    )
    return {k: f in on for k, f in PLATFORM_APIS.items()}


async def start(api, container, os_name: str):
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    # SwiftShader's bucket on every host: a Windows identity's masked WebGL has none for another OS's GPU
    body = {"name": f"api-{os_name}", "environment": {"webgl": "swiftshader", **environment(os_name)},
            "browser_build_id": builds[str(NATIVE.resolve())]["id"]}  # fmt: skip
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    return p, container.browsers.socket_path(p["id"])


async def run(sock, expression: str, gesture: bool = False) -> Any:
    """`gesture`: as after a person's click. The activation reaches the renderer with the evaluation and the browser by
    its own message, which another service's request could overtake: so the page is activated first, then called."""
    if gesture:
        await control.call(sock, "evaluate", {"expression": "0", "user_gesture": True})
        await asyncio.sleep(0.3)  # well within the 5 s of a transient activation
    return await control.call(sock, "evaluate", {"expression": expression, "timeout": 60})


async def timed(sock, expression: str) -> list[Any]:
    return await run(sock, TIMED.replace("EXPR", expression), gesture=True)  # type: ignore[no-any-return]


async def test_an_android_profile_has_androids_api_set_and_answers(api, container, page):
    p, sock = await start(api, container, "android")
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        assert seen["apis"] == expected("android")
        assert {k: seen["apis"][k] for k in ("bluetooth", "hid", "local_font_access")} == {
            "bluetooth": True,
            "hid": int(MANIFEST["chromium_version"].split(".")[0]) >= 158,  # 158: WebHID stable on Android too (json5)
            "local_font_access": False,
        }  # the Pixel 9a's own capture (collector 1.0.0, Chrome 157)
        assert seen["answers"] == {
            "bluetooth.availability": True,  # the phone's radio, the host's adapter never asked
            "contacts.properties": ["email", "name", "tel", "address", "icon"],
            "digital_goods": "OperationError: unsupported context",  # a browser tab, not a Trusted Web Activity
            "permission.nfc": "prompt",  # Android's default (Linux: denied)
            "permission.keyboard-lock": "TypeError",  # no such permission on Android
            "permission.pointer-lock": "TypeError",
            "permission.local-fonts": "TypeError",  # FontAccess is off on Android
        }
        name, message, ms = await timed(sock, SHARE)  # the share sheet, dismissed
        assert (name, message) == ("AbortError", "Share canceled") and ms >= 1100, (name, message, ms)
        assert await run(sock, TWO_SHARES, gesture=True) == ["AbortError", "NotAllowedError"]  # no "earlier share"
        assert (await timed(sock, LONG_SHARE))[:2] == [
            "NotAllowedError",
            "Failed to execute 'share' on 'Navigator': Permission denied",
        ]
        assert await run(sock, CONTACTS, gesture=True) == "[]"  # the picker, dismissed
        name, message, ms = await timed(sock, BLUETOOTH)
        assert (name, message) == ("NotFoundError", "User cancelled the requestDevice() chooser.") and ms >= 1100
        nfc = "Failed to execute 'scan' on 'NDEFReader': NFC permission request denied."  # Android's prompt, dismissed
        assert (await timed(sock, NFC))[:2] == ["NotAllowedError", nfc]
        assert await run(sock, "1 + 1") == 2  # the renderer survived every call (no service missing)
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        assert (report["params"]["api_platform"], report["accuracy"]["api_platform"]) == (PATCHED, "class")
        assert (report["params"]["api_answers"], report["accuracy"]["api_answers"]) == (PATCHED, "plausible")
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.parametrize("os_name", ["macos", "windows"])
async def test_a_desktop_profile_has_its_platforms_api_set_and_answers(api, container, page, os_name):
    p, sock = await start(api, container, os_name)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        assert seen["apis"] == expected(os_name)
        assert seen["apis"]["web_share"] and seen["apis"]["bluetooth"] and seen["apis"]["local_font_access"]
        assert seen["apis"]["barcode_detector"] is (os_name == "macos")  # Shape Detection: macOS, not Windows
        assert seen["apis"]["notification_image"] is (os_name != "macos")
        assert seen["answers"]["bluetooth.availability"] is True
        assert (seen["answers"]["permission.nfc"], seen["answers"]["contacts.properties"]) == ("TypeError", None)
        assert seen["answers"]["permission.keyboard-lock"] != "TypeError"
        name, message, ms = await timed(sock, SHARE)
        assert (name, message) == ("AbortError", "Share canceled") and ms >= 1100
        assert await run(sock, TWO_SHARES, gesture=True) == ["AbortError", "InvalidStateError"]  # desktop's rule
        assert await run(sock, "1 + 1") == 2
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_linux_profile_keeps_the_builds_own_set(api, container, page):
    p, sock = await start(api, container, "linux")
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        assert seen["apis"] == expected("linux")
        assert not seen["apis"]["web_share"] and not seen["apis"]["bluetooth"] and seen["apis"]["hid"]
        assert seen["answers"]["permission.nfc"] == "TypeError"
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_windows_profile_with_digital_goods_answers_without_ending_the_renderer(api, container, page):
    """Edge on Windows exposes getDigitalGoodsService (DigitalGoods): patch 0040 must bind DigitalGoodsFactory for
    desktop platforms too, or the first call ends the renderer with a bad Mojo message."""
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    body = {
        "name": "api-windows-dg",
        "environment": {"webgl": "swiftshader", **environment("windows"), "api_features": {"DigitalGoods": True}},
        "browser_build_id": builds[str(NATIVE.resolve())]["id"],
    }
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    sock = container.browsers.socket_path(p["id"])
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        assert seen["apis"]["digital_goods"] is True
        assert seen["answers"]["digital_goods"] == "OperationError: unsupported context"
        assert await run(sock, "1 + 1") == 2
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_devices_own_state_of_an_api_wins_over_the_platforms(api, container, page):
    """Device Lab's api_features: a Mac's Chrome with navigator.globalPrivacyControl (field trial), without
    document.browsingTopics and WebHID; the stock switches only, and the page keeps working."""
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    own = {"GlobalPrivacyControlApi": True, "TopicsAPI": False, "WebHID": False}
    body = {"name": "api-own", "environment": {**environment("macos"), "api_features": own,
                                               "global_privacy_control": False},  # a new profile's default: True
            "browser_build_id": builds[str(NATIVE.resolve())]["id"]}  # fmt: skip
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    sock = container.browsers.socket_path(p["id"])
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        keys = "['globalPrivacyControl' in navigator, navigator.globalPrivacyControl, 'browsingTopics' in document, 'hid' in navigator]"
        assert await run(sock, keys) == [True, False, False, False]
        assert await run(sock, "1 + 1") == 2
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


def test_a_devices_api_state_holds_against_the_variations_seeds_field_trial(tmp_path):
    """Google's seed has ForcedOn_GlobalPrivacyControlApi (the base feature --enable-features turns on here): a session
    of a device without navigator.globalPrivacyControl (an Android tablet's Chrome in desktop mode, a Linux identity)
    showed it; the launch's switches keep the device's state."""
    import subprocess

    env = BrowserEnvironmentConfig.model_validate({**environment("linux"), "api_features": {
        "GlobalPrivacyControlApi": False}})  # fmt: skip
    flags = emulation.platform_flags(env, MANIFEST)
    page = "data:text/html,<script>document.write('gpc:' + ('globalPrivacyControl' in navigator))</script>"

    def shown(*switches: str) -> str:
        profile = tmp_path / str(len(switches))
        r = subprocess.run([str(NATIVE), "--headless", "--no-first-run", f"--user-data-dir={profile}",
                            "--enable-features=GlobalPrivacyControlApi", *SESSION_HEADLESS_FLAGS, *switches,
                            "--dump-dom", page],
                           capture_output=True, text=True, timeout=120)  # fmt: skip
        return r.stdout.rsplit("gpc:", 1)[-1].split("<", 1)[0]

    assert shown() == "true"  # the seed's group alone
    assert shown(*flags) == "false", flags


async def test_a_device_lab_session_of_an_android_device_applies_and_checks_the_set(api, container):
    """Collector 1.2.0 values of an Android device (synthetic: no real capture has them yet) against the session."""
    from lds.diagnostics.browser import CAPTURE_PAGE
    from tests.integration.test_devicelab_sessions import lab_profile, need_patched_build, rows, session
    from tests.integration.test_devicelab_sessions import stop as stop_session

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    await need_patched_build(container)
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())  # its capabilities.answers: Android's
    apis = next(o for o in doc["observations"] if (o["category"], o["name"]) == ("capabilities", "apis"))
    next(o for o in doc["observations"] if o["name"] == "os_version")["value"] = HINTS["android"]["platform_version"]
    apis["value"].update(expected("android"))
    lab = await lab_profile(api, doc, enabled_adapters={"webgl": False, "audio": False, "fonts": False})
    s = await session(api, container, lab["id"])
    got = rows(s)
    for parameter, acc in (("capabilities.apis.platform", "class"), ("capabilities.answers", "plausible")):
        row = got[parameter]
        assert (row["result"], row["mechanism"], row["accuracy"]) == ("APPLIED", PATCHED, acc), row
        assert row["observed"] == row["requested"] == row["source"], row
    await stop_session(api, s)


@pytest.mark.skipif("gzip_header" not in MANIFEST.get("features", []), reason="no LDS Chromium build with patch 0192")
@pytest.mark.parametrize(("os_name", "system"), [("windows", 10), ("macos", 19), ("android", 3), ("linux", 3)])
async def test_gzip_names_the_profiles_system(api, container, page, os_name, system):
    """The tenth byte of the gzip header CompressionStream writes is the system Chrome's zlib was built for (10 NTFS,
    19 Darwin, 3 Unix), in a page and in a worker; the rest is the same on every system."""
    p, sock = await start(api, container, os_name)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        pack = """async () => { const out = {}
          for (const format of ['gzip', 'deflate']) {
            const s = new Blob(['abc'.repeat(99)]).stream().pipeThrough(new CompressionStream(format))
            out[format] = [...new Uint8Array(await new Response(s).arrayBuffer())]
          }
          const back = new Blob([new Uint8Array(out.gzip)]).stream().pipeThrough(new DecompressionStream('gzip'))
          return [out.gzip.slice(0, 10), out.deflate.slice(0, 2), (await new Response(back).text()).length]
        }"""
        worker = f"""new Promise((resolve, reject) => {{
          const w = new Worker(URL.createObjectURL(new Blob([`({pack})().then(postMessage)`])))
          w.onmessage = (e) => resolve(e.data); w.onerror = () => reject(new Error('worker')) }})"""
        expected_bytes = [[31, 139, 8, 0, 0, 0, 0, 0, 0, system], [120, 156], 297]
        assert await run(sock, f"({pack})()") == expected_bytes
        assert await run(sock, worker) == expected_bytes
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
