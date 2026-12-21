"""Real LDS profiles (API, runtime, control evaluate) with the LDS Chromium: per-profile noise and GPU identity.
Pages come from a loopback server reached as two sites,
http://127.0.0.1:<port>/ and http://localhost:<port>/.

- device mode: no seed switch on the command line; canvas exports and offline audio identical on both sites and
  on reload (stable; equality with an unpatched build is not compared here).
- profile mode with noise_readback off (needs profile_noise): the canvas toDataURL hashes and the offline
  audio sum are identical on both sites, after reload and after stop/start; two profiles differ; both differ from
  device mode; getImageData equals device mode exactly; the text toDataURL keeps every non-opaque pixel of device
  mode and of getImageData, and every offline-audio sample in the summed window changes by less than 2^-15 relative (P7).
- a build without profile_noise refuses to start a profile-mode profile (noise_unsupported, status ERROR).
- GPU identity device and masked, as a page sees them; a build without webgl_identity refuses to start them.

The profiles run on NATIVE when it is installed; a feature counts only when LDS trusts the build's lds-build.json
(its chrome_sha256 is the binary's).
"""

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest

from lds.runtime import control
from lds.runtime.browser import emulation, gpu
from lds.runtime.browser.discovery import lds_patch_info
from tests.conftest import NATIVE_CHROME, chromium_or_skip, record_gpu_baseline
from tests.support import lds_noise_model as M

pytestmark = pytest.mark.chromium

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def features() -> set[str]:
    return set((lds_patch_info(NATIVE) or {}).get("features", [])) if NATIVE.is_file() else set()


NOISE = pytest.mark.skipif("profile_noise" not in features(), reason="pending: this build lacks profile_noise")


@pytest.fixture(autouse=True)
def _need_chromium():
    chromium_or_skip()


@pytest.fixture
def settings(settings):
    # profiles without a build use this one, not whichever patched build is found (the build features() describes)
    if NATIVE.is_file():
        settings.chromium_path = NATIVE
    return settings


class _Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<!doctype html><title>noise</title><p>noise probe</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def sites():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    yield f"http://127.0.0.1:{port}/", f"http://localhost:{port}/"
    server.shutdown()


# A common fingerprinting canvas (text and geometry images, read with toDataURL) and audio (sum of |samples| 4500..4999 of
# a compressed triangle) sources, plus getImageData of the same canvases and the page's view of the GPU identity.
PROBE = r"""(async () => {
  const b64 = (d) => { let s = ''; for (const v of d) s += String.fromCharCode(v); return btoa(s); };
  const hex = async (s) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',
    typeof s === 'string' ? new TextEncoder().encode(s) : s))).map(b => b.toString(16).padStart(2, '0')).join('');
  const t = document.createElement('canvas'); t.width = 240; t.height = 60;
  const x = t.getContext('2d');
  x.textBaseline = 'alphabetic'; x.fillStyle = '#f60'; x.fillRect(100, 1, 62, 20);
  x.fillStyle = '#069'; x.font = '11pt "Times New Roman"'; x.fillText('Cwm fjordbank gly \u{1F603}', 2, 15);
  x.fillStyle = 'rgba(102, 204, 0, 0.2)'; x.font = '18pt Arial'; x.fillText('Cwm fjordbank gly \u{1F603}', 4, 45);
  const g = document.createElement('canvas'); g.width = 122; g.height = 110;
  const y = g.getContext('2d'); y.globalCompositeOperation = 'multiply';
  for (const [c, cx, cy] of [['#f2f', 40, 40], ['#2ff', 80, 40], ['#ff2', 60, 80]]) {
    y.fillStyle = c; y.beginPath(); y.arc(cx, cy, 40, 0, Math.PI * 2, true); y.closePath(); y.fill();
  }
  y.fillStyle = '#f9c'; y.arc(60, 60, 60, 0, Math.PI * 2, true); y.arc(60, 60, 20, 0, Math.PI * 2, true);
  y.fill('evenodd');
  const text = t.toDataURL(), geometry = g.toDataURL();
  const render = async () => {
    const ctx = new OfflineAudioContext(1, 5000, 44100);
    const osc = ctx.createOscillator(); osc.type = 'triangle'; osc.frequency.value = 10000;
    const comp = ctx.createDynamicsCompressor();
    for (const [k, v] of [['threshold', -50], ['knee', 40], ['ratio', 12], ['attack', 0], ['release', 0.25]])
      comp[k].value = v;
    osc.connect(comp); comp.connect(ctx.destination); osc.start(0);
    return Array.from((await ctx.startRendering()).getChannelData(0).subarray(4500, 5000));
  };
  const sum = (d) => d.reduce((s, v) => s + Math.abs(v), 0);
  const samples = await render();
  const gl = document.createElement('canvas').getContext('webgl');
  const dbg = gl && gl.getExtension('WEBGL_debug_renderer_info');
  const canvas = [await hex(text), await hex(geometry)];
  const twice = t.toDataURL() === text && g.toDataURL() === geometry;
  // one readback only: Chromium moves the canvas to the CPU at the 2nd, which unpremultiplies with other rounding
  const td = x.getImageData(0, 0, 240, 60).data;
  return {
    canvas, twice,
    pixels: [await hex(td), await hex(y.getImageData(0, 0, 122, 110).data)],
    text_png: text, text_px: b64(td),
    audio: [sum(samples), sum(await render())],
    samples,
    identity: gl ? {dbg: !!dbg, unmasked: dbg ? [gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL),
                                                    gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)] : null} : null,
  };
})()"""


async def call(container, pid, method, **params):
    return await control.call(container.browsers.socket_path(pid), method, params, timeout=60)


async def create(api, environment):
    r = await api.post("/profiles", json={"name": "noise", "environment": {"webgl": "swiftshader", **environment}})
    assert r.status_code == 201, r.text
    return r.json()


async def start(api, pid):
    r = await api.post(f"/profiles/{pid}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text


async def probe(container, pid, url):
    nav = await call(container, pid, "navigate", url=url)
    assert nav["ok"], nav
    res = await call(container, pid, "evaluate", expression=PROBE)
    assert res["twice"] and res["audio"][0] == res["audio"][1], res  # stable within the page (no 'unstable' canvas)
    return res


async def cmdline(container, pid) -> str:
    """The browser's command line, plus the names of the switches the runtime handed it in its switches file (a
    build with switches_file: their values are on no command line; the noise comparisons show they act)."""
    status = await call(container, pid, "status")

    cmd = " ".join(psutil.Process(status["browser_pid"]).cmdline())
    from_file = status["emulation"]["switches_file"]
    assert bool(from_file) == ("--lds-switches-file=" in cmd) and not [n for n in from_file if f"--{n}" in cmd], cmd
    return cmd + "".join(f" --{n}" for n in from_file)


async def runs(api, container, pid, sites, restart=True):
    """The probe on site A, site B, site A again (reload) and, after stop/start, site A."""
    a, b = sites
    out = [await probe(container, pid, a), await probe(container, pid, b), await probe(container, pid, a)]
    if restart:
        assert (await api.post(f"/profiles/{pid}/stop")).status_code == 200
        await start(api, pid)
        out.append(await probe(container, pid, a))
    return out


def fingerprint(res):
    return res["canvas"], res["audio"][0]


async def test_device_mode_has_no_switch_and_is_stable(api, container, sites):
    """Device mode gets no seed switch and its output is static. That it equals an unpatched build's output is
    the Chromium unit's claim (the patch is inert without the switch); it is not compared here."""
    p = await create(api, {"noise": "device"})  # a new profile defaults to "profile"
    assert p["environment"]["noise"] == "device" and len(p["environment"]["noise_seed"]) == 32  # drawn, unused
    await start(api, p["id"])
    assert "--lds-farbling-seed" not in await cmdline(container, p["id"])
    got = await runs(api, container, p["id"], sites)
    assert len({json.dumps(fingerprint(r)) for r in got}) == 1, [fingerprint(r) for r in got]
    assert len({json.dumps(r["pixels"]) for r in got}) == 1
    await api.post(f"/profiles/{p['id']}/stop")


@pytest.mark.skipif("profile_noise" in features(), reason="the build has profile_noise")
async def test_profile_mode_refused_on_a_build_without_profile_noise(api, container):
    p = await create(api, {"noise": "profile"})
    assert p["compatibility"]["params"]["noise"] == "UNSUPPORTED"
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 422 and r.json()["code"] == "noise_unsupported", r.text
    assert (await api.get(f"/profiles/{p['id']}")).json()["status"] == "ERROR"


@pytest.mark.skipif("webgl_identity" in features(), reason="the build has webgl_identity")
async def test_gpu_identity_refused_on_a_build_without_webgl_identity(api):
    for ident in ({"mode": "masked"}, {"mode": "device", "unmasked_renderer": "ANGLE (LDS, Lab GPU, D3D11)"}):
        p = await create(api, {"webgl_identity": ident})
        assert p["compatibility"]["params"]["webgl_identity"] == "UNSUPPORTED"
        r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
        assert r.status_code == 422 and r.json()["code"] == "webgl_identity_unsupported", r.text
        assert (await api.get(f"/profiles/{p['id']}")).json()["status"] == "ERROR"


@NOISE
async def test_profile_mode_is_static_per_profile_and_differs_between_profiles(api, container, sites):
    # New profiles default to profile noise including getImageData. Keep raw pixels as the clean reference.
    device = await create(api, {"noise": "device", "noise_readback": False})
    await start(api, device["id"])
    assert "--lds-farbling-seed" not in await cmdline(container, device["id"])
    base = await probe(container, device["id"], sites[0])
    await api.post(f"/profiles/{device['id']}/stop")

    results, samples, texts = {}, {}, {}
    for name in ("P", "Q"):
        p = await create(api, {"noise": "profile", "noise_readback": False})
        seed = p["environment"]["noise_seed"]
        await start(api, p["id"])
        switches = await cmdline(container, p["id"])  # the value itself, or the name of a file switch
        assert f"--lds-farbling-seed={seed}" in switches or ("--lds-farbling-seed" in switches and seed not in switches)
        got = await runs(api, container, p["id"], sites)
        assert len({json.dumps(fingerprint(r)) for r in got}) == 1, (name, [fingerprint(r) for r in got])
        for r in got:  # getImageData stays exact: the device's pixels
            assert r["pixels"] == base["pixels"], name
        results[name] = fingerprint(got[0])
        samples[name] = got[0]["samples"]
        texts[name] = got[0]["text_png"]
        await api.post(f"/profiles/{p['id']}/stop")
    p_canvas, p_audio = results["P"]
    q_canvas, q_audio = results["Q"]
    d_canvas, d_audio = fingerprint(base)
    assert p_canvas != q_canvas and p_audio != q_audio  # P12: profiles differ
    assert p_canvas != d_canvas and q_canvas != d_canvas and d_audio not in (p_audio, q_audio)  # and differ from device
    assert all(a != b for a, b in zip(p_canvas, d_canvas, strict=True))  # both canvas images carry the noise
    device_png, px = M.decode_png(base["text_png"])[2], base64.b64decode(base["text_px"])
    assert any(0 < px[i + 3] < 255 for i in range(0, len(px), 4))  # the text's anti-aliased edges
    v3 = "profile_noise_v3" in features()

    def kept(got: bytes, want: bytes) -> bool:
        if v3:  # the translucent rule: within 1 (bit 0 before v4), the premultiplied value and alpha kept
            return M.premultiply(got) == M.premultiply(want) and max(abs(a - b) for a, b in zip(got, want, strict=True)) <= 1
        return got == want

    for name in ("P", "Q"):  # P7: toDataURL keeps every non-opaque pixel as drawn (premultiplied), and before
        # profile_noise_v3 exactly (L8), as device mode's toDataURL has it (getImageData may unpremultiply with other
        # rounding: it reads the canvas on the CPU)
        png = M.decode_png(texts[name])[2]
        bad = [
            i // 4 for i in range(0, len(px), 4) if px[i + 3] < 255 and not kept(png[i : i + 4], device_png[i : i + 4])
        ]
        assert not bad, (
            name,
            [(q, list(device_png[4 * q : 4 * q + 4]), list(png[4 * q : 4 * q + 4])) for q in bad[:4]],
        )
        if v3:
            assert any(px[i + 3] < 255 and png[i : i + 4] != px[i : i + 4] for i in range(0, len(px), 4)), name
    for name in ("P", "Q"):  # P7: every sample's relative change < 2^-15 (a zero sample stays zero)
        pairs = list(zip(samples[name], base["samples"], strict=True))
        assert all(p == d or abs(p - d) < abs(d) * 2**-15 for p, d in pairs), name
        assert any(p != d for p, d in pairs), name


@NOISE
async def test_new_seed_changes_the_fingerprint_and_keeping_it_does_not(api, container, sites):
    p = await create(api, {"noise": "profile"})
    await start(api, p["id"])
    before = fingerprint(await probe(container, p["id"], sites[0]))
    await api.post(f"/profiles/{p['id']}/stop")
    env = {k: v for k, v in p["environment"].items() if k != "noise_seed"}  # a PATCH replaces the environment
    kept = await api.patch(f"/profiles/{p['id']}", json={"environment": {**env, "timezone": "UTC"}})
    assert kept.json()["environment"]["noise_seed"] == p["environment"]["noise_seed"]
    await start(api, p["id"])
    assert fingerprint(await probe(container, p["id"], sites[1])) == before
    await api.post(f"/profiles/{p['id']}/stop")
    await api.patch(f"/profiles/{p['id']}", json={"environment": {**env, "noise_seed": None}})  # "New seed"
    await start(api, p["id"])
    assert fingerprint(await probe(container, p["id"], sites[0])) != before
    await api.post(f"/profiles/{p['id']}/stop")


@pytest.mark.skipif("webgl_identity" not in features(), reason="this build lacks webgl_identity")
async def test_gpu_identity_device_and_masked(api, container, sites):
    strings = {"unmasked_vendor": "LDS Lab Vendor", "unmasked_renderer": "ANGLE (LDS, Lab GPU (0x00001234), D3D11)"}
    p = await create(api, {"webgl_identity": {"mode": "device", **strings}})
    assert p["compatibility"]["params"]["webgl_identity"] == "EMULATED (LDS patch)"
    await start(api, p["id"])
    seen = (await probe(container, p["id"], sites[0]))["identity"]
    assert seen == {"dbg": True, "unmasked": [strings["unmasked_vendor"], strings["unmasked_renderer"]]}, seen
    rep = (await api.post(f"/profiles/{p['id']}/diagnostics")).json()
    assert rep["analysis"]["checks"]["webgl_identity"]["result"] == "match", rep["analysis"]["checks"]
    assert rep["analysis"]["checks"]["noise"]["result"] in ("unverified", "stable")
    again = (await api.post(f"/profiles/{p['id']}/diagnostics")).json()["analysis"]["checks"]["noise"]
    assert again["result"] == "stable", again  # device output is static on one build
    await api.post(f"/profiles/{p['id']}/stop")

    m = await create(api, {"webgl_identity": {"mode": "masked"}})
    await start(api, m["id"])
    seen = (await probe(container, m["id"], sites[1]))["identity"]
    # WebGL on SwiftShader: masked is the software bucket, never SwiftShader's own strings
    assert seen == {"dbg": True, "unmasked": gpu.table()["software"]["strings"]}, seen
    await api.post(f"/profiles/{m['id']}/stop")


@NOISE
@pytest.mark.skipif("webgl_identity" not in features(), reason="this build lacks webgl_identity")
async def test_device_lab_sessions_of_one_lab_profile_share_the_noise(api, container):
    """A lab profile with GPU identity 'device' and profile noise: the capture page in the session sees the
    snapshot's strings; every session of the profile renders the same offline audio, a duplicate (own seed) not."""
    from lds.diagnostics.browser import CAPTURE_PAGE
    from tests.integration.test_devicelab_sessions import lab_profile, rows, session, stop
    from tests.unit.test_devicelab_report import host_doc

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    await record_gpu_baseline(container)  # headed on Xvfb: WebGL auto needs the host's baseline
    doc = host_doc()
    device = {"webgl.unmasked_vendor": "Intel", "webgl.unmasked_renderer": "Mesa Intel(R) UHD Graphics 620 (KBL GT2)"}
    for o in doc["observations"]:
        if o["category"] == "gpu" and o["name"] in device:
            o["value"] = device[o["name"]]
    lab = await lab_profile(
        api,
        doc,
        enabled_adapters={"fonts": False},
        configuration_settings={"webgl": {"identity": "device"}, "noise": "profile"},
    )
    seen = []
    for _ in range(2):
        s = await session(api, container, lab["id"])
        got = rows(s)
        for p, value in device.items():
            row = got[f"gpu.{p}"]
            assert row["result"] == "APPLIED" and row["observed"] == value, row
            assert row["mechanism"] == "EMULATED (LDS patch)" and "reported strings only" in row["reason"], row
        assert got["fingerprint.noise"]["result"] == "INFO" and got["fingerprint.noise"]["mechanism"], got[
            "fingerprint.noise"
        ]
        if not emulation.ARM_HOST:  # an arm64 host has no x86 audio class: the row says it is unavailable here
            assert "profile noise on" in got["audio.offline_render_hash"]["reason"]
        seen.append(got["fingerprint.noise"]["observed"]["audio.offline_render_hash"])
        await stop(api, s)
    dup = (await api.post(f"/device-lab/profiles/{lab['id']}/duplicate")).json()
    s = await session(api, container, dup["id"])
    other = rows(s)["fingerprint.noise"]["observed"]["audio.offline_render_hash"]
    await stop(api, s)
    assert seen[0] and seen[0] == seen[1] and other != seen[0], (seen, other)
