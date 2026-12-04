"""A device's motion sensors, battery, link, voices, speech recognition and WebAuthn answers in the LDS Chromium build
(patches 0044, 0045, 0047, 0048), through real profiles and no DevTools Emulation command
or script: a phone at rest (devicemotion at 60 Hz with gravity and its pose, deviceorientation, the Generic Sensor
API), on discharge and on Wi-Fi; a Windows PC (no sensors, mains, Windows's voices, Windows Hello); a Linux one (no
platform authenticator). Speech recognition with the profile's virtual microphone ends with no-speech. A Device Lab
session of an Android device captured with collector 1.4.0 (synthetic values) is checked against the plan. Needs a
build installed by native/chromium/build.sh with patches 0044-0048 (LDS_NATIVE_CHROME selects it); runs as a regular
user."""

import copy
import itertools
import json
import math
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lds.runtime import control
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import PATCHED
from tests.conftest import NATIVE_CHROME, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
NEEDED = {"sensors", "battery_status", "connection", "speech_voices", "speech_recognition", "webauthn_answers"}


def _manifest() -> dict[str, Any]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())  # type: ignore[no-any-return]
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
    "linux": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
    "Safari/537.36",
}
HINTS = {
    "android": {"platform": "Android", "platform_version": "17.0.0", "mobile": True, "model": "Pixel 9a"},
    "windows": {"platform": "Windows", "platform_version": "19.0.0", "architecture": "x86", "bitness": "64"},
    "linux": {"platform": "Linux", "architecture": "x86", "bitness": "64"},
}
PHONE = {"screen": {"width": 412, "height": 915}, "viewport": {"width": 412, "height": 839}, "mobile": True,
         "device_scale_factor": 2.625, "max_touch_points": 5}  # fmt: skip
# what the device's own capture page records (capture/src/core/collect/surfaces.ts), in one expression
PROBE = """(async () => {
  const listen = (type, ms) => new Promise((res) => { const got = []; const f = (e) => got.push(e)
    addEventListener(type, f); setTimeout(() => { removeEventListener(type, f); res(got) }, ms) })
  const [motion, orientation, absolute] = await Promise.all([listen('devicemotion', 1000),
    listen('deviceorientation', 1000), listen('deviceorientationabsolute', 1000)])
  const m = motion.at(-1), g = m?.accelerationIncludingGravity, o = orientation.at(-1), a = absolute.at(-1)
  const generic = {}
  for (const name of ['Accelerometer', 'LinearAccelerationSensor', 'GravitySensor', 'Gyroscope', 'Magnetometer',
                      'AbsoluteOrientationSensor', 'RelativeOrientationSensor'])
    generic[name] = typeof window[name] !== 'function' ? 'unsupported' : await new Promise((res) => {
      const s = new window[name]({ frequency: 10 }); const t = setTimeout(() => { s.stop(); res('timeout') }, 1500)
      s.onreading = () => { clearTimeout(t); s.stop(); res('reading') }
      s.onerror = (e) => { clearTimeout(t); res(e.error?.name ?? 'error') }; s.start() })
  const b = await navigator.getBattery()
  const fin = (v) => (Number.isFinite(v) ? v : null)
  const voices = await new Promise((res) => { const v = speechSynthesis.getVoices(); if (v.length) return res(v)
    speechSynthesis.onvoiceschanged = () => res(speechSynthesis.getVoices()); setTimeout(() => res([]), 2000) })
  const caps = await PublicKeyCredential.getClientCapabilities()
  return {
    sensors: { motion: { events: motion.length, interval: m?.interval ?? null, rotation: m?.rotationRate?.alpha != null,
                         g: g && g.x !== null ? [g.x, g.y, g.z] : null, acceleration: m?.acceleration?.x != null },
               orientation: { events: orientation.length, alpha: o?.alpha ?? null, beta: o?.beta ?? null,
                              gamma: o?.gamma ?? null, absolute: o?.absolute ?? null },
               absolute: { events: absolute.length, alpha: a?.alpha ?? null }, generic },
    battery: { level: b.level, charging: b.charging, charging_time: fin(b.chargingTime),
               discharging_time: fin(b.dischargingTime) },
    connection: { type: navigator.connection.type ?? null, downlink_max: navigator.connection.downlinkMax === undefined
                  ? 'undefined' : fin(navigator.connection.downlinkMax) },
    voices: voices.map((v) => [v.name, v.lang, v.localService, v.default, v.voiceURI]),
    webauthn: { uvpaa: await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(),
                conditional: await PublicKeyCredential.isConditionalMediationAvailable(),
                capabilities: Object.fromEntries(Object.entries(caps).filter(([k]) => !k.startsWith('extension:'))) },
  }
})()"""
# the Generic Sensor API at the rate a page asks for: each reading's timestamp (ms) for one second
RATE = """(async () => { const out = {}
  for (const name of ['Accelerometer', 'Gyroscope'])
    out[name] = await new Promise((res) => { const s = new window[name]({ frequency: 60 }); const ts = []
      s.onreading = () => ts.push(s.timestamp); s.onerror = (e) => res(e.error?.name ?? 'error'); s.start()
      setTimeout(() => { s.stop(); res(ts) }, 1000) })
  const got = await new Promise((res) => { const got = []; const g = (e) => e.accelerationIncludingGravity
    const f = (e) => got.push([e.timeStamp, JSON.stringify([g(e).x, g(e).y, g(e).z,
      ...['alpha', 'beta', 'gamma'].map((k) => e.rotationRate[k])])])
    addEventListener('devicemotion', f); setTimeout(() => { removeEventListener('devicemotion', f); res(got) }, 1600) })
  const t0 = (got[0]?.[0] ?? 0) + 300  // one second once the pump runs
  const ms = got.filter(([t]) => t >= t0 && t < t0 + 1000).map(([, m]) => m)
  out.motion = [ms.length, ms.filter((m, i) => i && m !== ms[i - 1]).length]  // events, new values
  return out })()"""
NFC = """(async () => { const r = new NDEFReader(); const out = {}
  try { await r.scan(); out.scan = 'started' } catch (e) { out.scan = e.name }
  const c = new AbortController(); setTimeout(() => c.abort(), 500)
  try { await r.write('lds', { signal: c.signal }); out.write = 'written' } catch (e) { out.write = e.name }
  return out })()"""
SPEAK = """new Promise((res) => { const u = new SpeechSynthesisUtterance('hello big world'); const evs = []
  const t0 = performance.now(); u.onstart = () => evs.push(['start'])
  u.onboundary = (e) => evs.push(['boundary', e.name, e.charIndex, e.charLength])
  u.onend = () => { evs.push(['end', Math.round(performance.now() - t0)]); res(evs) }
  u.onerror = (e) => res(['error', e.error]); speechSynthesis.speak(u) })"""
RECOGNIZE = """new Promise((res) => { const r = new webkitSpeechRecognition(); const evs = []; const t0 = performance.now()
  for (const t of ['start', 'audiostart', 'soundstart', 'speechstart', 'audioend', 'result', 'nomatch'])
    r.addEventListener(t, () => evs.push(t))
  r.onerror = (e) => evs.push(['error', e.error, Math.round(performance.now() - t0)])
  r.onend = () => { evs.push('end'); res(evs) }; r.start(); setTimeout(() => res(['timeout', ...evs]), 30000) })"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<!doctype html><title>lds</title><p>device surfaces"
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
    settings.helper_socket = HELPER  # v4l2loopback cameras (test_a_phones_camera_looks_the_way_the_profile_says)
    return settings


def identity(os_name: str) -> dict[str, Any]:
    major = MANIFEST["chromium_version"].split(".")[0]
    # the device's sensors and battery, not the new profile's privacy defaults (sensors blocked, battery fixed)
    return {"user_agent": UA[os_name].format(major=major), "client_hints": HINTS[os_name], "block_sensors": False,
            "battery": "host"}  # fmt: skip


async def start(api, container, env: dict[str, Any], **body: Any):
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    # SwiftShader's bucket on every host: a Windows identity's masked WebGL has none for another OS's GPU
    body = {"name": "surfaces", "environment": {"webgl": "swiftshader", **env}, "browser_build_id": builds[str(NATIVE.resolve())]["id"], **body}
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING", p
    return p, container.browsers.socket_path(p["id"])


async def run(sock, expression: str, timeout: int = 60, gesture: bool = False) -> Any:
    """`gesture`: as after a person's click (speechSynthesis.speak() needs one, as in Chrome everywhere)."""
    params = {"expression": expression, "timeout": timeout, "user_gesture": gesture}
    return await control.call(sock, "evaluate", params)


def env_of(p: dict[str, Any]) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig.model_validate(p["environment"])


async def test_a_phone_lies_at_rest_on_discharge_and_on_wifi(api, container, page):
    p, sock = await start(api, container, {**identity("android"), **PHONE})
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        s, pose = seen["sensors"], emulation.sensors(env_of(p))  # the profile's seed: its pose at rest
        motion, orient = s["motion"], s["orientation"]
        assert motion["events"] >= 40 and motion["interval"] == 16, motion  # 60 Hz, as Chrome on Android
        assert motion["rotation"] and motion["acceleration"]
        assert abs(math.hypot(*motion["g"]) - 9.80665) < 0.25, motion  # gravity, Chromium rounds to 0.1 m/s^2
        beta = math.degrees(math.atan2(motion["g"][1], math.hypot(motion["g"][0], motion["g"][2])))
        assert abs(beta - pose.beta) < 1.5 and abs(orient["beta"] - pose.beta) < 0.5, (s, pose)
        assert abs(orient["gamma"] - pose.gamma) < 0.5 and orient["alpha"] is not None and orient["absolute"] is False
        assert abs((s["absolute"]["alpha"] - pose.alpha + 180) % 360 - 180) < 0.5, (
            s,
            pose,
        )  # north from the magnetometer
        assert s["generic"] == {
            "Accelerometer": "reading", "LinearAccelerationSensor": "reading", "GravitySensor": "reading",
            "Gyroscope": "reading", "Magnetometer": "unsupported",  # Chrome exposes it behind a flag only
            "AbsoluteOrientationSensor": "reading", "RelativeOrientationSensor": "reading",
        }  # fmt: skip
        rate = await run(sock, RATE)  # 60 Hz as Chrome on Android caps a phone's sensors, not Chromium's default 10
        for name in ("Accelerometer", "Gyroscope"):  # continuous sensors: a reading per period, rounded or not
            ts = rate[name]
            assert isinstance(ts, list) and len(ts) >= 30, (name, rate)  # 10 Hz would give about 10 (thresholds: load)
            gaps = sorted(b - a for a, b in itertools.pairwise(ts))
            assert abs(gaps[len(gaps) // 2] - 1000 / 60) < 4, (name, gaps)
        events, fresh = rate["motion"]
        assert events >= 40 and fresh >= 30, rate  # devicemotion's values are new at 60 Hz too, not every 6th
        if "api_platform" in MANIFEST["features"]:  # WebNFC is Android's API set (patch 0040)
            await control.call(sock, "cdp", {"method": "Browser.grantPermissions",
                                             "params": {"origin": page.rstrip("/"), "permissions": ["nfc"]}})  # fmt: skip
            # WebNFC with "nfc" granted: Android's reader with no tag near (patch 0040), the renderer lives on
            assert await run(sock, NFC) == {"scan": "started", "write": "AbortError"}
            assert await run(sock, "1 + 1") == 2
        battery = emulation.battery_status(env_of(p))
        assert battery is not None and not battery.charging and battery.times is False  # Chrome on Android
        assert seen["battery"] == {"level": battery.level, "charging": False, "charging_time": None,
                                   "discharging_time": None}  # fmt: skip
        assert seen["connection"] == {"type": "wifi", "downlink_max": None}  # Infinity: Wi-Fi's subtype is unknown
        assert seen["voices"] == []  # no class list for Android: the capture gives the device's
        assert seen["webauthn"]["uvpaa"] is True and seen["webauthn"]["conditional"] is True
        assert seen["webauthn"]["capabilities"]["hybridTransport"] is True  # a phone's radio, not this host's
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        for key, acc in (("sensors", "plausible"), ("battery_status", "plausible"), ("connection", "class"),
                         ("webauthn", "class"), ("speech_recognition", "plausible")):  # fmt: skip
            assert (report["params"][key], report["accuracy"][key]) == (PATCHED, acc), key
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_windows_pc_has_no_sensors_mains_its_voices_and_windows_hello(api, container, page):
    p, sock = await start(api, container, identity("windows"))
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, PROBE)
        s = seen["sensors"]
        assert s["motion"]["events"] == 1 and s["motion"]["g"] is None  # one event with nulls, as a desktop
        assert (s["orientation"]["events"], s["orientation"]["beta"]) == (1, None)
        assert set(s["generic"].values()) == {"NotReadableError", "unsupported"}, s["generic"]
        assert seen["battery"] == {"level": 1, "charging": True, "charging_time": 0, "discharging_time": None}
        assert seen["connection"] == {"type": None, "downlink_max": "undefined"}  # desktop Chrome: no downlinkMax
        want = [[v.name, v.lang, v.local, i == 0, v.name] for i, v in enumerate(emulation.WINDOWS_VOICES)]
        assert seen["voices"] == want  # in Chrome's order, the first the default, voiceURI the name
        assert seen["webauthn"]["uvpaa"] is True and seen["webauthn"]["capabilities"]["passkeyPlatformAuthenticator"]
        evs = await run(sock, SPEAK, gesture=True)
        assert evs[:4] == [["start"], ["boundary", "word", 0, 5], ["boundary", "word", 6, 3],
                           ["boundary", "word", 10, 5]] and evs[4][0] == "end", evs  # fmt: skip
        assert 800 <= evs[4][1] <= 3000, evs  # 15 characters at about 14 a second, silently
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        assert (report["params"]["speech_voices"], report["accuracy"]["speech_voices"]) == (PATCHED, "plausible")
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_linux_pc_has_no_platform_authenticator_and_captured_answers_are_exact(api, container, page):
    caps = {"conditionalCreate": False, "conditionalGet": True, "hybridTransport": True, "immediateGet": False,
            "passkeyPlatformAuthenticator": True, "relatedOrigins": True, "signalAllAcceptedCredentials": False,
            "signalCurrentUserDetails": False, "signalUnknownCredential": False,
            "userVerifyingPlatformAuthenticator": True}  # fmt: skip
    voices = [{"name": "English United States", "lang": "en-US"}, {"name": "Čeština", "lang": "cs-CZ", "local": False}]
    major = MANIFEST["chromium_version"].split(".")[0]
    chrome = {"client_hints": {**HINTS["linux"], "brands": [{"brand": "Google Chrome", "version": major}]}}
    google = [[v.name, v.lang, False, i == 0, v.name] for i, v in enumerate(emulation.GOOGLE_VOICES)]
    for env, want in (
        ({}, {"uvpaa": False, "hybrid": False, "voices": []}),  # Chromium on Linux: no voices without speech-dispatcher
        (chrome, {"uvpaa": False, "hybrid": False, "voices": google}),  # Google Chrome: its network voices
        ({"webauthn": {"uvpaa": True, "capabilities": caps}, "speech_voices": voices}, None),
    ):
        p, sock = await start(api, container, {**identity("linux"), **env})
        try:
            assert (await control.call(sock, "navigate", {"url": page}))["ok"]
            seen = await run(sock, PROBE)
            if want:
                assert seen["webauthn"]["uvpaa"] is want["uvpaa"]
                assert seen["webauthn"]["capabilities"]["hybridTransport"] is want["hybrid"]  # no host Bluetooth asked
                assert seen["voices"] == want["voices"]
            else:  # the device's own capabilities exactly, the voices in its order
                assert seen["webauthn"] == {"uvpaa": True, "conditional": True, "capabilities": caps}
                assert seen["voices"] == [["English United States", "en-US", True, True, "English United States"],
                                          ["Čeština", "cs-CZ", False, False, "Čeština"]]  # fmt: skip
                report = (await api.post(f"/profiles/{p['id']}/validate")).json()
                assert report["accuracy"]["webauthn"] == report["accuracy"]["speech_voices"] == "bit_exact"
        finally:
            await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif(shutil.which("pulseaudio") is None, reason="pulseaudio missing")
async def test_speech_recognition_hears_nobody_on_the_profiles_microphone(api, container, page):
    media = {"microphone": "virtual", "microphone_source": {"kind": "silence"}, "microphone_label": "Microphone"}
    p, sock = await start(api, container, {**identity("android"), **PHONE}, media=media,
                          permissions={"microphone": "granted"})  # fmt: skip
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        evs = await run(sock, RECOGNIZE, timeout=60)
        assert evs[:2] == ["start", "audiostart"] and evs[-1] == "end", evs
        error = next(e for e in evs if isinstance(e, list))
        assert error[:2] == ["error", "no-speech"] and 7000 <= error[2] <= 15000, evs  # not "network": no Google key
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


LISTEN = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({audio: true}), ctx = new AudioContext()
  await Promise.race([ctx.resume(), new Promise((r) => setTimeout(r, 2000))])
  const an = ctx.createAnalyser(); an.fftSize = 8192; ctx.createMediaStreamSource(s).connect(an)
  await new Promise((r) => setTimeout(r, 1500))
  const f = new Float32Array(an.frequencyBinCount); an.getFloatFrequencyData(f)
  let k = 0; for (let i = 1; i < f.length; i++) if (f[i] > f[k]) k = i
  const out = {peak: Math.round(k * ctx.sampleRate / an.fftSize), rate: ctx.sampleRate,
               channels: ctx.destination.maxChannelCount, label: s.getAudioTracks()[0].label}
  s.getTracks().forEach((t) => t.stop()); return out })()"""


async def test_a_stream_microphone_plays_live_with_no_audio_server(api, container, tmp_path):
    """0068 through LDS: a profile's stream microphone (an HTTP radio here) is what LDS writes into the engine's ring,
    its output format the profile's; no PulseAudio is started (its socket never appears)."""
    if "audio_live" not in MANIFEST.get("features", []) or not shutil.which("ffmpeg"):
        pytest.skip("needs an LDS Chromium build with audio_live (0068) and ffmpeg")
    import functools
    import subprocess
    from http.server import SimpleHTTPRequestHandler

    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", "60", str(tmp_path / "radio.wav")], check=True)  # fmt: skip
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    (tmp_path / "index.html").write_text("<!doctype html><title>lds</title><p>radio")
    media = {"microphone": "virtual", "microphone_label": "Microphone",
             "microphone_source": {"kind": "stream", "url": base + "radio.wav"}}  # fmt: skip
    env = {**identity("android"), **PHONE, "audio_output": {"sample_rate": 44100, "channels": 2}}
    p, sock = await start(api, container, env, media=media, permissions={"microphone": "granted"})
    try:
        a_dir = container.browsers.run_dir / f"a-{p['id'][:13]}"
        assert (a_dir / "mic.ring").is_file() and not (a_dir / "pa.sock").exists(), sorted(a_dir.iterdir())
        assert (await control.call(sock, "navigate", {"url": base}))["ok"]
        seen = await run(sock, LISTEN)
        assert 430 <= seen["peak"] <= 450 and (seen["rate"], seen["channels"]) == (44100, 2), seen
        assert seen["label"] == "Default", seen  # as on Android (0066)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
        server.shutdown()


async def test_a_stream_a_program_sends_is_the_profiles_live_camera(api, container, page):
    """0069 through LDS (one's own stream from a program): a program sends (ffmpeg pushing UDP in
    real time, as OBS pushes), LDS receives it into the engine camera's ring, framed by the camera's settings, and
    the profile's Chromium plays it live (red and blue by turns)."""
    if "camera_live" not in MANIFEST.get("features", []) or not shutil.which("ffmpeg"):
        pytest.skip("needs an LDS Chromium build with camera_live (0069) and ffmpeg")
    import socket
    import subprocess

    from tests.integration.test_native_cameras_codecs_wheel_fonts import LIVE_CAMERA

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    source = {"kind": "stream", "url": f"udp://127.0.0.1:{port}", "listen": True}
    body = {"name": "OBS", "backend": "chromium_fake_capture", "os_label": "FaceTime HD Camera", "source": source,
            "settings": {"width": 640, "height": 480, "fps": 15, "fit": "cover"}}  # fmt: skip
    cam = (await api.post("/cameras", json=body)).json()
    sender = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "color=c=black:size=320x240:rate=15,format=rgb24,"
         "geq=r='255*lt(mod(T,0.8),0.4)':g=0:b='255*gte(mod(T,0.8),0.4)'", "-t", "60", "-c:v", "mpeg2video",
         "-f", "mpegts", f"udp://127.0.0.1:{port}?pkt_size=1316"],
    )  # fmt: skip
    try:
        assert (await api.post(f"/cameras/{cam['id']}/start")).json()["device_path"].endswith(".ring")
        p, sock_path = await start(api, container, identity("windows"), camera_id=cam["id"],
                                   permissions={"camera": "granted"})  # fmt: skip
        try:
            assert (await control.call(sock_path, "navigate", {"url": page}))["ok"]
            seen = await run(sock_path, LIVE_CAMERA)
        finally:
            await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
    finally:
        sender.kill()
        await api.post(f"/cameras/{cam['id']}/stop")
    assert seen["size"] == [640, 480] and "red" in seen["seen"] and "blue" in seen["seen"], seen


# a helper named explicitly (a private one on its own socket): this test never creates devices through the running
# service's /run/lds-helper.sock by default
HELPER = Path(os.environ.get("LDS_HELPER_SOCKET", "/nonexistent/lds-helper.sock"))
FACING = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({ video: true }); const t = s.getVideoTracks()[0]
  const out = { label: t.label, settings: t.getSettings().facingMode ?? null, caps: t.getCapabilities().facingMode ?? null }
  t.stop()
  out.devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput')
    .map((d) => [d.label, d.getCapabilities().facingMode ?? null])
  try { const b = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { exact: 'environment' } } })
        out.exact = b.getVideoTracks()[0].label; b.getTracks().forEach((x) => x.stop()) }
  catch (e) { out.exact = e.name }
  return out
})()"""


@pytest.mark.skipif(not HELPER.exists() or shutil.which("ffmpeg") is None, reason="no LDS_HELPER_SOCKET or ffmpeg")
async def test_a_phones_camera_looks_the_way_the_profile_says(api, container, page):
    """Patch 0046: a phone profile's v4l2loopback camera is its front camera by default, and the way a
    capture says by its name; facingMode constraints select by it."""
    label = "LDS Phone Cam"
    cam = (await api.post("/cameras", json={"name": label, "os_label": label, "backend": "v4l2loopback",
                                            "source": {"kind": "test_pattern"},
                                            "settings": {"width": 640, "height": 480, "fps": 15}})).json()  # fmt: skip
    assert (await api.post(f"/cameras/{cam['id']}/start")).json()["status"] == "running"
    try:
        captured = {"camera2 1, facing front": "user", "camera2 0, facing back": "environment"}  # the device's names
        for env, want in (({}, "user"), ({"camera_facing": {label: "environment"}}, "environment"),
                          ({"camera_facing": captured}, "user")):  # fmt: skip
            p, sock = await start(api, container, {**identity("android"), **PHONE, **env}, camera_id=cam["id"],
                                  permissions={"camera": "granted"})  # fmt: skip
            try:
                assert (await control.call(sock, "navigate", {"url": page}))["ok"]
                seen = await run(sock, FACING)
                assert (seen["label"], seen["settings"], seen["caps"]) == (label, want, [want]), seen
                assert seen["devices"] == [[label, [want]]], seen
                assert seen["exact"] == (label if want == "environment" else "OverconstrainedError"), seen
                report = (await api.post(f"/profiles/{p['id']}/validate")).json()
                assert (report["params"]["camera_facing"], report["accuracy"]["camera_facing"]) == (PATCHED, "class")
            finally:
                await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
        # a desktop's webcam faces nowhere, as this machine's
        p, sock = await start(api, container, identity("windows"), camera_id=cam["id"],
                              permissions={"camera": "granted"})  # fmt: skip
        try:
            assert (await control.call(sock, "navigate", {"url": page}))["ok"]
            seen = await run(sock, FACING)
            assert seen["settings"] is None and seen["caps"] in (None, []), seen
        finally:
            await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
    finally:
        await api.post(f"/cameras/{cam['id']}/stop")


def capture_1_4(doc: dict[str, Any]) -> dict[str, Any]:
    """An Android capture with these collector 1.4.0 values (synthetic: no real capture has them yet)."""
    doc = copy.deepcopy(doc)
    doc["collector_version"] = "1.4.0"
    generic = {"Accelerometer": "reading", "LinearAccelerationSensor": "reading", "GravitySensor": "reading",
               "Gyroscope": "reading", "Magnetometer": "unsupported", "AbsoluteOrientationSensor": "reading",
               "RelativeOrientationSensor": "reading"}  # fmt: skip
    values = {
        "sensors": {
            "permission_required": False,
            "generic": generic,
            "motion": {"events": 59, "interval": 16, "gravity": 9.79, "acceleration": True, "rotation": True},
            "orientation": {"events": 41, "alpha": True, "beta": True, "gamma": True, "absolute": False},
            "absolute": {"events": 37, "alpha": True},
        },
        "battery": {"level": 0.47, "charging": False, "charging_time": None, "discharging_time": None},
        "connection": {
            "type": "wifi",
            "downlink_max": None,
            "effective_type": "4g",
            "rtt": 50,
            "downlink": 10,
            "save_data": False,
        },
        "media_devices": [
            {"kind": "audioinput", "label": "", "facing": None},
            {"kind": "videoinput", "label": "", "facing": None},
        ],
        "speech_voices": [
            {"name": "English United States", "lang": "en-US", "local": True, "default": True, "uri": None},
            {"name": "Deutsch Deutschland", "lang": "de-DE", "local": True, "default": False, "uri": None},
        ],
        "webauthn": {
            "uvpaa": True,
            "conditional": True,
            "capabilities": {
                "conditionalCreate": True,
                "conditionalGet": True,
                "hybridTransport": True,
                "passkeyPlatformAuthenticator": True,
                "relatedOrigins": True,
                "userVerifyingPlatformAuthenticator": True,
            },
        },
    }
    doc["observations"] = [o for o in doc["observations"] if (o["category"], o["name"]) not in
                           {("capabilities", n) for n in values}]  # fmt: skip
    for name, value in values.items():
        doc["observations"].append({"category": "capabilities", "name": name, "value": value, "status": "available",
                                    "source": "synthetic", "method": "api", "note": ""})  # fmt: skip
    return doc


async def test_a_device_lab_session_of_an_android_device_applies_and_checks_its_surfaces(api, container):
    from lds.diagnostics.browser import CAPTURE_PAGE
    from tests.integration.test_devicelab_sessions import lab_profile, need_patched_build, rows, session
    from tests.integration.test_devicelab_sessions import stop as stop_session

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    await need_patched_build(container)
    doc = capture_1_4(json.loads((FIXTURES / "android_chrome.json").read_text()))
    lab = await lab_profile(api, doc, enabled_adapters={"webgl": False, "audio": False, "fonts": False})
    s = await session(api, container, lab["id"])
    got = rows(s)
    for parameter, acc in (("capabilities.sensors", "plausible"), ("capabilities.battery", "plausible"),
                           ("capabilities.connection", "class"), ("capabilities.speech_voices", "bit_exact"),
                           ("capabilities.webauthn", "bit_exact")):  # fmt: skip
        row = got[parameter]
        assert (row["result"], row["mechanism"], row["accuracy"]) == ("APPLIED", PATCHED, acc), row
    assert got["capabilities.sensors"]["observed"] == got["capabilities.sensors"]["source"]  # the device's shape
    assert got["capabilities.battery"]["observed"]["level"] == 0.47
    assert got["capabilities.media_devices"]["result"] == "NOT_REQUESTED"  # the capture saw no camera names
    assert got["capabilities.speech_recognition"]["result"] == "INFO"
    await stop_session(api, s)
