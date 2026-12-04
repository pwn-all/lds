"""A profile moved to another host keeps its fingerprint (transfer, launch, fingerprint views on every
OS). LDS_TRANSFER_DIR names a directory the two hosts share (copied between them). Without profile.ldsprofile there,
this host creates the profile (a Windows PC's identity, its own noise seed, WebGL on SwiftShader so no host GPU takes
part, DejaVu Sans from the font library as its font set), starts it, records what a page reads (fingerprint-<host>.json) and exports it with its browser data; with one,
it imports the package, starts the profile on this host's build and compares every value with the exporting host's.
Each host's record stays in the directory, so a third host compares with both. Needs the LDS Chromium build of the
host (LDS_NATIVE_CHROME); runs as a regular user (sandbox)."""

import json
import os
import platform
import sys
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import control
from lds.runtime.browser.discovery import manifest_path
from tests.conftest import NATIVE_CHROME, chromium_or_skip

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
TRANSFER = os.environ.get("LDS_TRANSFER_DIR")
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(not TRANSFER, reason="LDS_TRANSFER_DIR names the directory two hosts share"),
]
HOST = f"{sys.platform}-{platform.machine().lower()}"
# WebAudio's float math: the identity's x86 class (0034's x64-avx) cannot run on Apple Silicon (no x86 code there, the
# project's rule), so a Mac computes with its own NEON paths and vDSP (Accelerate) and the sum differs in the 6th decimal
# between an x86 and an arm64 host; everything else, the canvases included, must match
CPU_BOUND = {"audio"}


def cpu(host: str) -> str:
    return "arm64" if host.rsplit("-", 1)[-1] in ("arm64", "aarch64") else "x86_64"


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
      "Safari/537.36")  # fmt: skip
ENV = {
    "client_hints": {"platform": "Windows", "platform_version": "19.0.0", "architecture": "x86", "bitness": "64"},
    "screen": {"width": 1920, "height": 1080}, "viewport": {"width": 1536, "height": 730},
    "languages": ["de-DE", "de", "en-US", "en"], "locale": "de-DE", "timezone": "Europe/Berlin",
    "platform": "Win32", "hardware_concurrency": 8, "device_memory": 8, "webgl": "swiftshader", "webgl_identity": {"mode": "masked"},
    "noise": "profile", "headless": True,
}  # fmt: skip
if os.environ.get("LDS_TRANSFER_DSF"):  # the profile's scale factor (text takes it: subpixel positioning above 1)
    ENV["device_scale_factor"] = float(os.environ["LDS_TRANSFER_DSF"])
# What a page reads: identity, locale, screen, WebGL's strings and parameters, and the noised exports (canvas, audio)
PROBE = r"""(async () => {
  const sha = async (t) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(t))))
    .map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
  const uad = navigator.userAgentData;
  const high = uad ? await uad.getHighEntropyValues(['platformVersion', 'architecture', 'bitness', 'model',
    'fullVersionList']) : null;
  const gl = document.createElement('canvas').getContext('webgl');
  const dbg = gl && gl.getExtension('WEBGL_debug_renderer_info');
  const params = gl ? [gl.MAX_TEXTURE_SIZE, gl.MAX_VERTEX_ATTRIBS, gl.MAX_VARYING_VECTORS, gl.MAX_RENDERBUFFER_SIZE,
    gl.ALIASED_LINE_WIDTH_RANGE].map((p) => String(gl.getParameter(p))) : [];
  const c = document.createElement('canvas'); c.width = 240; c.height = 60; const x = c.getContext('2d');
  x.textBaseline = 'top'; x.font = '16px Arial'; x.fillStyle = '#f60'; x.fillRect(100, 1, 62, 20);
  x.fillStyle = '#069'; x.fillText('Cwm fjordbank glyphs vext quiz', 2, 15); x.fillStyle = 'rgba(102, 204, 0, 0.7)';
  x.beginPath(); x.arc(50, 30, 20, 0, Math.PI * 2); x.fill();
  const ac = new OfflineAudioContext(1, 4500, 44100); const o = ac.createOscillator(); o.type = 'triangle';
  o.frequency.value = 1e4; const k = ac.createDynamicsCompressor(); o.connect(k); k.connect(ac.destination); o.start(0);
  const buf = await ac.startRendering(); let audio = 0; const d = buf.getChannelData(0);
  for (let i = 4000; i < 4500; i++) audio += Math.abs(d[i]);
  return {
    ua: navigator.userAgent, platform: navigator.platform, languages: navigator.languages,
    uad: uad ? { brands: uad.brands, mobile: uad.mobile, platform: uad.platform, high } : null,
    hc: navigator.hardwareConcurrency, dm: navigator.deviceMemory, touch: navigator.maxTouchPoints,
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone, offset: new Date(2026, 0, 1).getTimezoneOffset(),
    number: (1234567.891).toLocaleString(), date: new Date(0).toLocaleString(),
    screen: [screen.width, screen.height, screen.availWidth, screen.availHeight, screen.colorDepth, devicePixelRatio],
    inner: [innerWidth, innerHeight],
    webgl: gl ? [gl.getParameter(gl.VENDOR), gl.getParameter(gl.RENDERER),
      dbg && gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL), dbg && gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL),
      await sha(params.join('|')), await sha(gl.getSupportedExtensions().join(','))] : null,
    canvas: await sha(c.toDataURL()), audio: audio.toFixed(6),
    canvas_text: await (async () => { const t = document.createElement('canvas'); t.width = 240; t.height = 30;
      const g = t.getContext('2d'); g.font = '16px "DejaVu Sans"'; g.fillText('Cwm fjordbank glyphs vext quiz', 2, 20);
      return [await sha(t.toDataURL()), g.measureText('Cwm fjordbank glyphs vext quiz').width]; })(),
    canvas_shapes: await (async () => { const t = document.createElement('canvas'); t.width = 120; t.height = 60;
      const g = t.getContext('2d'); g.fillStyle = 'rgba(102, 204, 0, 0.7)'; g.beginPath(); g.arc(50, 30, 20, 0, 7);
      g.fill(); return sha(t.toDataURL()); })(),
    // a path without trigonometry: Skia's CPU raster alone (an arc's points come from the C library's sin and cos)
    canvas_poly: await (async () => { const t = document.createElement('canvas'); t.width = 120; t.height = 60;
      const g = t.getContext('2d'); g.fillStyle = 'rgba(102, 204, 0, 0.7)'; g.beginPath(); g.moveTo(10.3, 5.7);
      g.lineTo(97.1, 22.9); g.bezierCurveTo(60.2, 70.4, 30.8, 10.1, 12.6, 51.3); g.closePath(); g.fill();
      return sha(t.toDataURL()); })(),
    fonts: ['Arial', 'Segoe UI', 'Calibri', 'Consolas', 'Helvetica', 'Menlo', 'DejaVu Sans', 'Ubuntu', 'Noto Sans',
      'Roboto'].filter((f) => ['monospace', 'serif'].some((b) => { x.font = `20px ${b}`;
        const w = x.measureText('mmmmmmmmmmlli10OO').width; x.font = `20px "${f}", ${b}`;
        return x.measureText('mmmmmmmmmmlli10OO').width !== w; })),
  };
})()"""


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<!doctype html><title>transfer</title><p>LDS"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


async def fingerprint(api, container, profile_id: str) -> dict:
    r = await api.post(f"/profiles/{profile_id}/start", params={"wait": True})
    assert r.json().get("status") == "RUNNING", r.text
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sock = container.browsers.socket_path(profile_id)
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{server.server_port}/"}))["ok"]
        return await control.call(sock, "evaluate", {"expression": PROBE, "timeout": 60})  # type: ignore[no-any-return]
    finally:
        server.shutdown()
        await api.post(f"/profiles/{profile_id}/stop", params={"wait": True})


async def test_a_moved_profile_keeps_its_fingerprint(api, container):
    chromium_or_skip()
    shared = Path(TRANSFER)  # type: ignore[arg-type]
    shared.mkdir(parents=True, exist_ok=True)
    package = shared / "profile.ldsprofile"
    if not package.exists():  # the exporting host
        major = json.loads(manifest_path(NATIVE).read_text(encoding="utf-8"))["chromium_version"]  # beside a .app
        env = {**ENV, "user_agent": UA.format(major=major.split(".")[0])}
        # its font set: DejaVu Sans from the font library, which the package carries (LDS_TRANSFER_FONT: its file)
        font = Path(os.environ.get("LDS_TRANSFER_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
        if not font.is_file():
            pytest.skip(f"no {font}: LDS_TRANSFER_FONT names a DejaVu Sans file")
        up = await api.post("/device-lab/fonts", files={"file": ("lds-transfer-sans.ttf", font.read_bytes(), "font/ttf")})
        assert up.status_code == 201, up.text
        env["fonts"] = {"families": ["DejaVu Sans"]}
        p = (await api.post("/profiles", json={"name": "transfer", "environment": env})).json()
        seen = await fingerprint(api, container, p["id"])
        (shared / f"fingerprint-{HOST}.json").write_text(json.dumps(seen, indent=2), encoding="utf-8")
        r = await api.post(f"/profiles/{p['id']}/export", json={"include_user_data": True})
        assert r.status_code == 200, r.text
        package.write_bytes((await api.get(f"/exports/{r.json()['file']}")).content)
        (shared / "exported-by").write_text(HOST, encoding="utf-8")
        return
    files = {"file": ("profile.ldsprofile", package.read_bytes(), "application/zip")}
    r = await api.post("/imports/package", files=files, data={"mode": "new"})
    assert r.status_code == 200, r.text
    profile_id = r.json()["profile_id"]
    seen = await fingerprint(api, container, profile_id)
    (shared / f"fingerprint-{HOST}.json").write_text(json.dumps(seen, indent=2), encoding="utf-8")
    origin = (shared / "exported-by").read_text(encoding="utf-8")
    before = json.loads((shared / f"fingerprint-{origin}.json").read_text(encoding="utf-8"))
    changed = {k: (before.get(k), v) for k, v in seen.items() if before.get(k) != v}
    known = CPU_BOUND if cpu(origin) != cpu(HOST) else set()
    if listed := sorted(changed.keys() & known):  # named in the run's report, never dropped silently
        warnings.warn(f"{origin} -> {HOST}: documented CPU-bound differences {listed} (WebAudio: NEON and vDSP on arm64)", stacklevel=1)
    changed = {k: v for k, v in changed.items() if k not in known}
    assert not changed, (origin, HOST, changed)
