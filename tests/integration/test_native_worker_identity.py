"""The profile's identity values in shared and service workers, as in the page and a dedicated worker.

LDS-patched Chromium launched directly (Playwright) with every identity switch, on the command line or through
--lds-switches-file: user agent and Client Hints (0001), platform, hardware concurrency, device memory, time zone (0002),
locale (0008), WebGL identity and capabilities in an OffscreenCanvas (0005, 0006), the noise seed (0007). Each context
reports what the page reports, and the profile's value, not the host's (a stock launch is the control). Requests the
workers make carry the profile's User-Agent and Accept-Language. Runs as a regular user (sandbox).
"""

import base64
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.conftest import NATIVE_CHROME, SESSION_GPU_FLAGS, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> list[str]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())["features"]
    except (OSError, ValueError, KeyError):
        return []


NEEDED = {
    "webgpu_masked",
    "user_agent",
    "client_hints",
    "platform",
    "hardware_concurrency",
    "device_memory",
    "timezone",
    "locale",
    "webgl_identity",
    "webgl_caps",
    "profile_noise",
}
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(not set(_features()) >= NEEDED, reason="no LDS Chromium build with the identity features"),
]

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
META = {
    "brands": [{"brand": "Chromium", "version": "157"}, {"brand": "Not_A Brand", "version": "24"}],
    "fullVersionList": [{"brand": "Chromium", "version": "157.0.1.2"}, {"brand": "Not_A Brand", "version": "24.0.0.0"}],
    "fullVersion": "157.0.1.2",
    "platform": "Windows",
    "platformVersion": "15.0.0",
    "architecture": "x86",
    "model": "",
    "bitness": "64",
    "mobile": False,
    "wow64": False,
}
IDENTITY = {
    "vendor": "WebKit",
    "renderer": "WebKit WebGL",
    "unmasked_vendor": "Google Inc. (Intel)",
    "unmasked_renderer": "ANGLE (Intel, Intel(R) UHD Graphics 620 Direct3D11 vs_5_0 ps_5_0, D3D11)",
    "webgpu": {"vendor": "intel", "architecture": "gen-9"},  # GPUAdapterInfo, also in shared and service workers
}
CAPS = {"limits": {"MAX_TEXTURE_SIZE": 4096}}
SEED = "0123456789abcdef0123456789abcdef"


def b64(value: object) -> str:
    return base64.b64encode(json.dumps(value).encode()).decode()


# Every value is read the same way in each context; the canvas export carries the profile's noise.
IDENTITY_JS = r"""
async function identity() {
  const uad = navigator.userAgentData;
  const high = await uad.getHighEntropyValues(['architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList',
                                               'uaFullVersion', 'wow64']);
  const c = new OffscreenCanvas(8, 8), g = c.getContext('webgl'), d = g.getExtension('WEBGL_debug_renderer_info');
  const t = new OffscreenCanvas(120, 30), x = t.getContext('2d');
  x.fillStyle = '#f60'; x.fillRect(0, 0, 120, 30); x.fillStyle = '#069'; x.font = '14px Arial'; x.fillText('LDS N7 \u{1F603}', 2, 20);
  const blob = await t.convertToBlob(), bytes = new Uint8Array(await blob.arrayBuffer());
  const headers = await (await fetch('/headers')).json();
  return {
    ua: navigator.userAgent, appVersion: navigator.appVersion, platform: navigator.platform,
    brands: uad.brands, mobile: uad.mobile, uadPlatform: uad.platform, high,
    hc: navigator.hardwareConcurrency, dm: navigator.deviceMemory, language: navigator.language, languages: navigator.languages,
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone, locale: Intl.DateTimeFormat().resolvedOptions().locale,
    date: new Date(0).toString(), number: (1234567.891).toLocaleString(),
    gl: [g.getParameter(g.VENDOR), g.getParameter(g.RENDERER), d && g.getParameter(d.UNMASKED_VENDOR_WEBGL),
         d && g.getParameter(d.UNMASKED_RENDERER_WEBGL), g.getParameter(g.MAX_TEXTURE_SIZE)],
    canvas: Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))).map(v => v.toString(16).padStart(2, '0')).join(''),
    headers: {ua: headers['user-agent'], language: headers['accept-language']},
    gpu: await navigator.gpu.requestAdapter().then(a => a && [a.info.vendor, a.info.architecture]),
  };
}
"""

SCRIPTS = {
    "/dedicated.js": IDENTITY_JS + "\nonmessage = async () => postMessage(await identity());",
    "/shared.js": IDENTITY_JS + "\nonconnect = async e => e.ports[0].postMessage(await identity());",
    "/service.js": IDENTITY_JS + "\nonmessage = async e => e.ports[0].postMessage(await identity());",
}

PROBE = """async () => { IDENTITY_JS
  const page = await identity();
  const dedicated = await new Promise((res, rej) => {
    const w = new Worker('/dedicated.js'); w.onmessage = e => res(e.data); w.onerror = e => rej(new Error(e.message)); w.postMessage(0); });
  const shared = await new Promise((res, rej) => {
    const w = new SharedWorker('/shared.js'); w.onerror = () => rej(new Error('shared worker')); w.port.onmessage = e => res(e.data); w.port.start(); });
  const reg = await navigator.serviceWorker.register('/service.js');
  const sw = reg.active || await new Promise(r => {
    const w = reg.installing || reg.waiting; w.onstatechange = () => { if (w.state === 'activated') r(w); }; });
  const service = await new Promise(r => { const ch = new MessageChannel(); ch.port1.onmessage = e => r(e.data); sw.postMessage(0, [ch.port2]); });
  return {page, dedicated, shared, service};
}""".replace("IDENTITY_JS", IDENTITY_JS)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/headers":
            body, kind = json.dumps({k.lower(): v for k, v in self.headers.items()}).encode(), "application/json"
        elif self.path in SCRIPTS:
            body, kind = SCRIPTS[self.path].encode(), "text/javascript"
        else:
            body, kind = b"<!doctype html><title>n7</title><body>n7</body>", "text/html"
        self.send_response(200)
        self.send_header("Content-Type", kind)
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


async def contexts(port: int, args: list[str]) -> dict:
    from playwright.async_api import async_playwright

    chromium_or_skip()
    flags = [
        f"--unsafely-treat-insecure-origin-as-secure=http://a.test:{port}",
        "--host-resolver-rules=MAP a.test 127.0.0.1",
        "--enable-unsafe-swiftshader",
        "--enable-unsafe-webgpu",  # a WebGPU adapter (SwiftShader) in every context
        "--use-webgpu-adapter=swiftshader",
        *SESSION_GPU_FLAGS,
        # Windows' WebGPU takes ANGLE's D3D11 adapter, which SwiftShader has not, unless --lds-webgpu-software (win-0028)
        *(["--lds-webgpu-software"] if SESSION_GPU_FLAGS else []),
        *args,
    ]
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(NATIVE), headless=True, args=flags)
        try:
            page = await browser.new_page()
            await page.goto(f"http://a.test:{port}/")
            return await page.evaluate(PROBE)
        finally:
            await browser.close()


PLAIN = [
    "--lds-platform=Win32",
    "--lds-hardware-concurrency=3",
    "--lds-device-memory=4",
    "--lds-timezone=Asia/Tokyo",
    "--lds-locale=de-DE",
    "--lang=de-DE",
    "--accept-lang=de-DE,de,en-US",
]
CARRIED = {
    "lds-ua-metadata": b64(META),
    "lds-webgl-identity": b64(IDENTITY),
    "lds-webgl-caps": b64(CAPS),
    "lds-farbling-seed": SEED,
}


def check_profile_values(res: dict) -> None:
    page = res["page"]
    assert page["ua"] == UA and page["platform"] == "Win32" and page["hc"] == 3 and page["dm"] == 4
    assert page["brands"] == META["brands"] and page["mobile"] is False and page["uadPlatform"] == "Windows"
    high = page["high"]
    assert high["platformVersion"] == "15.0.0" and high["architecture"] == "x86" and high["bitness"] == "64"
    assert high["fullVersionList"] == META["fullVersionList"] and high["uaFullVersion"] == "157.0.1.2"
    assert page["tz"] == "Asia/Tokyo" and page["locale"] == "de-DE" and page["language"] == "de-DE"
    assert page["languages"][:3] == ["de-DE", "de", "en-US"] and "GMT+0900" in page["date"]
    assert page["number"] == "1.234.567,891"
    assert page["gl"] == [
        IDENTITY["vendor"],
        IDENTITY["renderer"],
        IDENTITY["unmasked_vendor"],
        IDENTITY["unmasked_renderer"],
        4096,
    ]
    assert page["headers"] == {"ua": UA, "language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7"}
    assert page["gpu"] == ["intel", "gen-9"]
    for name in ("dedicated", "shared", "service"):
        assert res[name] == page, (name, {k: (page[k], v) for k, v in res[name].items() if page.get(k) != v})


async def test_identity_is_the_profiles_in_shared_and_service_workers(port):
    stock = await contexts(port, [])
    assert stock["page"]["ua"] != UA and stock["page"]["gl"][3] != IDENTITY["unmasked_renderer"]  # the control
    assert stock["page"]["gpu"] and stock["page"]["gpu"] != ["intel", "gen-9"]
    assert stock["page"]["tz"] != "Asia/Tokyo" and (sys.platform == "win32") == (stock["page"]["platform"] == "Win32")
    for name in ("dedicated", "shared", "service"):  # stock Chromium is consistent across contexts too
        assert stock[name]["ua"] == stock["page"]["ua"] and stock[name]["tz"] == stock["page"]["tz"], name
    res = await contexts(port, [*PLAIN, f"--user-agent={UA}", *(f"--{k}={v}" for k, v in CARRIED.items())])
    check_profile_values(res)
    assert res["page"]["canvas"] != stock["page"]["canvas"]  # the seed's noise, the same in every context


@pytest.mark.skipif("switches_file" not in _features(), reason="build without switches_file")
async def test_values_from_the_switches_file_reach_shared_and_service_workers(port):
    """Q2's file: renderers started for workers get the values from the environment, as pages' renderers do."""
    with tempfile.TemporaryDirectory(prefix="lds-n7-") as tmp:
        path = Path(tmp) / "switches.json"
        path.write_text(json.dumps(CARRIED))
        path.chmod(0o600)
        res = await contexts(port, [*PLAIN, f"--user-agent={UA}", f"--lds-switches-file={path}"])
        on_line = await contexts(port, [*PLAIN, f"--user-agent={UA}", *(f"--{k}={v}" for k, v in CARRIED.items())])
    check_profile_values(res)
    assert res == on_line
