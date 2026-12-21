"""A device's sensors, battery, link, cameras' facing, voices and WebAuthn answers without a browser (patches
0044-0048): the launch switches of a phone and a desktop by class and from a capture, what the resolver plans
from a collector 1.4.0 capture (and from an older one), the validator's mechanisms and accuracy, and the report's
comparisons."""

import base64
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from lds.devicelab.report import _same, observed
from lds.devicelab.resolve import HostInfo, predicted_sensors, resolve, sensor_shape
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import PATCHED, UNSUPPORTED, Context, validate
from tests.integration.test_native_device_surfaces import capture_1_4

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
ALL = frozenset(emulation.NATIVE_FEATURES | emulation.BUILD_ONLY_FEATURES)
SURFACES = frozenset({"sensors", "battery_status", "connection", "camera_facing", "speech_voices",
                      "speech_recognition", "webauthn_answers"})  # fmt: skip
ANDROID = {"user_agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 "
           "Mobile Safari/537.36", "client_hints": {"platform": "Android", "mobile": True}, "mobile": True,
           "noise_seed": "0123456789abcdef0123456789abcdef"}  # fmt: skip
NO_VOICES = "W10=" if sys.platform in ("win32", "darwin") else None  # an empty list, not this machine's SAPI or
# AVSpeechSynthesizer voices (emulation.device_surface_flags)
WINDOWS = {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/157.0.0.0 Safari/537.36", "client_hints": {"platform": "Windows"}}  # fmt: skip


def env(**kw) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig.model_validate(kw)


def switches(e: BrowserEnvironmentConfig, features=ALL, camera: str | None = None) -> dict[str, str]:
    flags = emulation.native_flags(e, frozenset(features), camera)
    return {f[2:].partition("=")[0]: f.partition("=")[2] for f in flags}


def doc_of(value: str):
    return json.loads(base64.b64decode(value))


def test_a_phone_gets_sensors_at_rest_a_battery_on_discharge_wifi_and_its_front_camera():
    e = env(**ANDROID)
    s = switches(e, camera="LDS Front")
    types, beta, gamma, alpha, seed = s["lds-sensors"].split(",")
    assert types == "agm" and abs(float(beta)) <= 1.5 and abs(float(gamma)) <= 1.5 and 0 <= float(alpha) < 360
    assert len(seed) == 16 and int(seed, 16) >= 0
    assert switches(e)["lds-sensors"] == s["lds-sensors"]  # the profile's: the same at every launch
    other = switches(env(**{**ANDROID, "noise_seed": "f" * 32}))
    assert other["lds-sensors"] != s["lds-sensors"]  # another profile, another pose and traits
    level, charging, rate, times = s["lds-battery"].split(",")
    assert 0.35 <= float(level) <= 0.95 and (charging, rate, times) == ("0", "0.08", "0")  # Android: no estimates
    assert s["lds-connection"] == "wifi,inf"
    assert doc_of(s["lds-camera-facing"]) == {"LDS Front": "user"}
    assert s.get("lds-speech-voices") == NO_VOICES  # no class list for Android: only a capture's
    assert s["lds-speech-recognition"] == "no-speech"
    assert doc_of(s["lds-webauthn"]) == {"uvpaa": True, "conditional": True, "hybrid": True}
    # the privacy setting wins: patch 0009's fixed battery, none of 0045's
    fixed = switches(env(**ANDROID, battery="fixed"))
    assert "lds-battery-fixed" in fixed and "lds-battery" not in fixed
    # without a build feature its switch is never passed (the browser would refuse an unknown one)
    assert not set(switches(e, ALL - SURFACES, "LDS Front")) & {
        "lds-sensors",
        "lds-battery",
        "lds-connection",
        "lds-camera-facing",
        "lds-speech-recognition",
        "lds-webauthn",
    }


def test_a_desktop_has_no_sensors_mains_and_its_platforms_voices_and_authenticator():
    s = switches(env(**WINDOWS), camera="Webcam")
    assert s["lds-sensors"] == "none" and s["lds-battery"] == "1,1,0,0"  # this machine's are never read
    assert "lds-connection" not in s and "lds-camera-facing" not in s  # desktop Chrome: no type; a webcam
    voices = doc_of(s["lds-speech-voices"])
    assert voices[0] == {"name": "Microsoft David - English (United States)", "lang": "en-US", "local": True}
    assert len(voices) == 22 and voices[3] == {"name": "Google Deutsch", "lang": "de-DE", "local": False}
    assert doc_of(s["lds-webauthn"])["uvpaa"] is True
    linux = switches(env())
    assert linux.get("lds-speech-voices") == NO_VOICES and doc_of(linux["lds-webauthn"]) == {
        "uvpaa": False,
        "conditional": True,
        "hybrid": False,
    }
    # a captured device's own values, exactly
    own = env(**WINDOWS, sensors={"types": ["accelerometer"], "beta": 10}, battery_status={"level": 0.5,
              "charging": False, "rate": 0.1}, speech_voices=[{"name": "Č", "lang": "cs"}],
              webauthn={"uvpaa": False, "capabilities": {"hybridTransport": False}},
              camera_facing={"Rear": "environment"})  # fmt: skip
    s = switches(own)
    assert s["lds-sensors"].startswith("a,10,0,0,") and s["lds-battery"] == "0.5,0,0.1,1"
    assert doc_of(s["lds-speech-voices"]) == [{"name": "Č", "lang": "cs", "local": True}]
    assert doc_of(s["lds-webauthn"]) == {"uvpaa": False, "conditional": True, "hybrid": True,
                                         "capabilities": {"hybridTransport": False}}  # fmt: skip
    assert "lds-camera-facing" not in s  # no camera, nothing to face
    assert doc_of(switches(own, camera="Rear")["lds-camera-facing"]) == {"Rear": "environment"}
    # Google Chrome on Linux: Google's network voices; Chromium (the build's own brands): none, as Chromium
    chrome = {"platform": "Linux", "brands": [{"brand": "Google Chrome", "version": "157"}]}
    lx = switches(env(user_agent=WINDOWS["user_agent"].replace("Windows NT 10.0; Win64; x64", "X11; Linux x86_64"),
                      client_hints=chrome))  # fmt: skip
    assert doc_of(lx["lds-speech-voices"])[1] == {"name": "Google US English", "lang": "en-US", "local": False}
    assert len(doc_of(lx["lds-speech-voices"])) == 19
    assert switches(env(client_hints={"platform": "Linux"})).get("lds-speech-voices") == NO_VOICES


def test_a_captured_facing_map_reaches_the_profiles_own_camera():
    """The capture names the device's cameras; the profile's v4l2loopback camera has its own name (patch 0046 matches
    by name): it looks as the device's front camera, and a camera of a captured name keeps that one's."""
    captured = {"camera2 1, facing front": "user", "camera2 0, facing back": "environment"}
    e = env(**ANDROID, camera_facing=captured)
    assert doc_of(switches(e, camera="LDS Webcam")["lds-camera-facing"]) == {"LDS Webcam": "user"}
    assert doc_of(switches(e, camera="camera2 0, facing back")["lds-camera-facing"]) == {
        "camera2 0, facing back": "environment"}  # fmt: skip
    rear = env(**ANDROID, camera_facing={"camera2 0, facing back": "environment"})
    assert doc_of(switches(rear, camera="LDS Webcam")["lds-camera-facing"]) == {"LDS Webcam": "environment"}
    assert "lds-camera-facing" not in switches(env(**ANDROID, camera_facing={}), camera="LDS Webcam")  # none


@pytest.mark.skipif(sys.platform != "linux", reason="v4l2loopback cameras are Linux's")
async def test_a_profile_sees_only_its_own_camera(api, container, tmp_path, monkeypatch):
    """Patch 0050: the launch passes the profile's own V4L2 device and nothing else, an empty list without a
    camera; a build without video_devices gets no switch (it would not start with one)."""
    import asyncio

    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    cams = container.browsers.camera_flags
    monkeypatch.setattr(cams, "chromium_flags", lambda _p, **_kw: asyncio.sleep(0, []))  # nothing to start here
    cam = (await api.post("/cameras", json={"name": "Front", "backend": "v4l2loopback"})).json()
    await cams._set(cam["id"], status="running", device_path="/dev/video7")  # lds-helper's device for it

    async def devices(features: list[str], camera: str | None) -> list[str]:
        build = await fake_build(container, tmp_path, features)
        body = {"name": "c", "browser_build_id": build, "camera_id": camera, "environment": schema_env()}
        p = (await api.post("/profiles", json=body)).json()
        spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
        return [a for a in spec.args if a.startswith("--lds-video-devices")]

    assert await devices(["video_devices"], cam["id"]) == ["--lds-video-devices=/dev/video7"]
    assert await devices(["video_devices"], None) == ["--lds-video-devices="]  # no camera at all
    assert await devices([], cam["id"]) == []
    await cams._set(cam["id"], backend="chromium_fake_capture", device_path="/tmp/feed.mjpeg")
    assert await cams.video_devices(SimpleNamespace(camera_id=cam["id"])) == []  # replaces V4L2: nothing to list


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing (the virtual microphone's WAV)")
async def test_a_macs_devices_are_named_in_the_profiles_language(api, container, tmp_path):
    """A Mac Chrome profile captured in Russian runs a German exit: its microphone, speakers (0066) and file camera
    (0065) have the names macOS gives them in German (lds.services.apple_names), Chrome's own suffixes kept."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    cams = container.browsers.camera_flags
    label = "Камера MacBook\u00a0Air (0000:0001)"
    body = {"name": "Mac", "backend": "chromium_fake_capture", "os_label": label}
    cam = (await api.post("/cameras", json=body)).json()
    await cams._set(cam["id"], status="ready", device_path=str(tmp_path / "feed.mjpeg"))
    build = await fake_build(container, tmp_path, ["audio_devices", "file_cameras"])
    media = {"microphone": "virtual", "microphone_source": {"kind": "silence"},
             "microphone_label": "Микрофон MacBook Air (Built-in)", "speakers_label": "Динамики MacBook Air (Built-in)"}
    mac = schema_env(platform="MacIntel", locale="de-DE", languages=["de-DE", "de", "en-US", "en"],
                     client_hints={"platform": "macOS"})  # fmt: skip
    body = {"name": "m", "browser_build_id": build, "camera_id": cam["id"], "environment": mac, "media": media}
    p = (await api.post("/profiles", json=body)).json()
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    arg = {a.split("=", 1)[0]: doc_of(a.split("=", 1)[1]) for a in spec.args if a.startswith("--lds-")}
    assert [d["name"] for d in arg["--lds-audio-devices"]["inputs"]] == ["MacBook Air-Mikrofon (Built-in)"]
    assert arg["--lds-audio-devices"]["outputs"] == ["MacBook Air-Lautsprecher (Built-in)"]
    assert arg["--lds-file-cameras"][0]["name"] == "MacBook\u00a0Air-Kamera"  # macOS 26's own German
    assert arg["--lds-file-cameras"][0]["model"] == "0000:0001"
    assert "audio_input" not in (spec.prefs.get("media") or {})  # Chrome's own order: "default" first
    # a MacBook's Chrome lists its microphone, then "Default - <it>" (its user picked it): Chrome's
    # ranking pref, under the names the session gives its devices
    body = {**body, "name": "m2", "media": {**media, "microphone_default_index": 1}}
    p = (await api.post("/profiles", json=body)).json()
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    ranking = spec.prefs["media"]["audio_input"]["user_preference_ranking"]
    assert ranking == ["MacBook Air-Mikrofon (Built-in)", "default"]


async def test_a_phones_cameras_are_all_listed(api, container, tmp_path):
    """A file camera with patch 0067 lists all of the phone's cameras, as a Samsung A37 does (four), each
    with its facing and modes, all playing the profile's camera file."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    cams = container.browsers.camera_flags
    cam = (await api.post("/cameras", json={"name": "A37", "backend": "chromium_fake_capture",
                                            "os_label": "camera 1, facing front"})).json()  # fmt: skip
    feed = str(tmp_path / "feed.mjpeg")
    await cams._set(cam["id"], status="ready", device_path=feed)
    facing = {"camera 1, facing front": "user", "camera 3, facing front": "user", "camera 2, facing back": "environment",
              "camera 0, facing back": "environment"}  # fmt: skip
    modes = {"camera 1, facing front": [[720, 1280, 30], [640, 480, 30], [3840, 2160, 30], [4000, 3000, 30]],
             "camera 3, facing front": [[480, 640, 30], [3264, 2448, 30]]}  # fmt: skip

    async def listed(features: list[str]) -> list[dict]:
        build = await fake_build(container, tmp_path, features)
        body = {"name": "a", "browser_build_id": build, "camera_id": cam["id"],
                "environment": schema_env(**ANDROID, camera_facing=facing, camera_formats=modes,
                                          fonts={"families": ["DejaVu Sans"]})}  # fmt: skip
        p = (await api.post("/profiles", json=body)).json()
        spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
        return next(doc_of(a.split("=", 1)[1]) for a in spec.args if a.startswith("--lds-file-cameras="))

    cams = await listed(["file_cameras", "camera_formats"])  # 0067: every camera, each with its own modes
    assert [(c["name"], c.get("facing"), c["file"]) for c in cams] == [(n, way, feed) for n, way in facing.items()]
    assert [c.get("formats") for c in cams] == [modes["camera 1, facing front"], modes["camera 3, facing front"],
                                                None, None]  # fmt: skip
    only = await listed(["file_cameras"])  # 0065 alone: one camera (one file, one device id), the file's own mode
    assert [(c["name"], c.get("formats")) for c in only] == [("camera 1, facing front", None)]


def test_the_schema_refuses_what_the_patches_refuse():
    for bad in ({"sensors": {"types": ["gyroscope"]}}, {"sensors": {"types": ["accelerometer"] * 2}},
                {"sensors": {"types": ["accelerometer"], "beta": 180}}, {"battery_status": {"level": 0, "charging": True}},
                {"battery_status": {"level": 1, "charging": True, "rate": 3}}, {"connection": {"type": "wimax"}},
                {"camera_facing": {"": "user"}}, {"camera_facing": {"a": "front"}},
                {"speech_voices": [{"name": ""}]}, {"speech_voices": [{"name": "a", "lang": "€"}]},
                {"webauthn": {"uvpaa": True, "capabilities": {"extension:prf": True}}}):  # fmt: skip
        with pytest.raises(ValidationError):
            BrowserEnvironmentConfig.model_validate(bad)


def test_the_validator_reports_the_mechanisms_and_honest_accuracy():
    def report(e, features=ALL):
        return validate(e, Context(runtime="chromium", isolation="process", build_patch={"features": sorted(features)},
                       build_version="157.0.8103.78"))

    r = report(env(**ANDROID))
    for key, acc in (("sensors", "plausible"), ("battery_status", "plausible"), ("connection", "class"),
                     ("camera_facing", "class"), ("speech_recognition", "plausible"), ("webauthn", "class")):  # fmt: skip
        assert (r.params[key], r.accuracy[key]) == (PATCHED, acc), key
    assert r.params["speech_voices"].startswith("NONE") and "speech_voices" not in r.accuracy  # no list: none
    w = report(env(**WINDOWS, webauthn={"uvpaa": True}))
    assert (w.accuracy["speech_voices"], w.accuracy["webauthn"]) == ("plausible", "bit_exact")  # class / captured
    old = report(env(**ANDROID), ALL - SURFACES)
    for key in ("sensors", "battery_status", "connection", "webauthn", "speech_recognition"):
        assert old.params[key] == UNSUPPORTED and key not in old.accuracy, key
    assert report(env(**ANDROID, battery="fixed")).params["battery_status"] == "NATIVE"  # patch 0009's setting
    assert (r.params["video_devices"], r.accuracy["video_devices"]) == (PATCHED, "bit_exact")  # its own cameras
    assert report(env(), ALL - {"video_devices"}).params["video_devices"] == UNSUPPORTED  # every camera of this host


def host(features=ALL) -> HostInfo:
    return HostInfo(host_os="linux", build={"id": "b", "version": "157.0.8103.78", "major": 157,
                                            "features": sorted(features)}, pulseaudio=True,
                    font_families=set())  # fmt: skip


def plan(doc: dict, features=ALL):
    d = DeviceSnapshotDoc.model_validate(doc)
    profile = LabProfileCreate.model_validate(
        {"name": "p", "source_snapshot_id": "s", "enabled_adapters": {"webgl": False, "audio": False, "fonts": False},
         "configuration_settings": {"noise_seed": "0123456789abcdef0123456789abcdef"}}
    )  # fmt: skip
    r = resolve(profile, {"s": d}, host(features))
    return r, {row.parameter: row for row in r.rows}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def test_a_1_4_capture_plans_the_devices_own_values():
    doc = capture_1_4(fixture("android_chrome"))
    for o in doc["observations"]:
        if o["name"] == "media_devices":  # a capture where the camera permission was already granted
            o["value"] = [{"kind": "videoinput", "label": "camera2 1, facing front", "facing": "user"},
                          {"kind": "videoinput", "label": "camera2 0, facing back", "facing": "environment"}]  # fmt: skip
    r, rows = plan(doc)
    assert r.env is not None
    assert r.env.sensors is not None and r.env.sensors.types == ["accelerometer", "gyroscope", "magnetometer"]
    assert r.env.battery_status is not None and (r.env.battery_status.level, r.env.battery_status.charging) == (
        0.47,
        False,
    )
    assert r.env.connection is not None and r.env.connection.type == "wifi" and r.env.connection.downlink_max is None
    assert r.env.camera_facing == {"camera2 1, facing front": "user", "camera2 0, facing back": "environment"}
    assert [v.name for v in r.env.speech_voices or []] == ["English United States", "Deutsch Deutschland"]
    assert r.env.webauthn is not None and r.env.webauthn.capabilities is not None
    for parameter, acc in (("capabilities.sensors", "plausible"), ("capabilities.battery", "plausible"),
                           ("capabilities.connection", "class"), ("capabilities.media_devices", "class"),
                           ("capabilities.speech_voices", "bit_exact"), ("capabilities.webauthn", "bit_exact")):  # fmt: skip
        row = rows[parameter]
        assert (row.plan, row.mechanism, row.accuracy) == ("APPLY", PATCHED, acc), row
    assert rows["capabilities.sensors"].requested == rows["capabilities.sensors"].source  # the device's shape
    assert rows["capabilities.media_devices"].requested == "user"  # the session's camera: the device's front one
    assert rows["capabilities.speech_recognition"].plan == "INFO"
    # a build without the patches: UNSUPPORTED rows, and their values leave the env
    r2, rows2 = plan(doc, ALL - SURFACES)
    for parameter in ("capabilities.sensors", "capabilities.battery", "capabilities.speech_voices"):
        assert rows2[parameter].plan == "UNSUPPORTED", rows2[parameter]
    assert r2.env is not None and r2.env.sensors is None and r2.env.speech_voices is None


def older(name: str) -> dict:
    """The fixture as a collector 1.3.0 capture had it: without the 1.4.0 values."""
    doc = fixture(name)
    new = {"sensors", "battery", "connection", "media_devices", "speech_voices", "webauthn"}
    doc["observations"] = [o for o in doc["observations"] if o["category"] != "capabilities" or o["name"] not in new]
    return doc


def test_an_older_capture_plans_the_class_and_says_so():
    r, rows = plan(older("android_chrome"))
    assert r.env is not None and r.env.sensors is not None and r.env.sensors.types == emulation.PHONE_SENSORS
    for parameter in ("capabilities.sensors", "capabilities.battery", "capabilities.connection",
                      "capabilities.webauthn"):  # fmt: skip
        assert rows[parameter].plan == "APPLY" and "collector 1.4.0" in rows[parameter].reason, rows[parameter]
    assert rows["capabilities.webauthn"].accuracy == "class"
    assert rows["capabilities.media_devices"].plan == rows["capabilities.speech_voices"].plan == "NOT_REQUESTED"
    _r, desk = plan(older("windows_chrome_nvidia"))
    assert desk["capabilities.sensors"].requested == predicted_sensors(emulation.sensors(env()))  # none
    assert desk["capabilities.battery"].requested == {"charging": True, "level": 1, "charging_time": True,
                                                      "discharging_time": False}  # fmt: skip
    assert desk["capabilities.speech_voices"].accuracy == "plausible"  # Chrome on Windows's voices


def row(parameter, requested) -> ExpectedRow:
    return ExpectedRow(adapter="browser", parameter=parameter, requested=requested, plan="APPLY")


def session(**values) -> DeviceSnapshotDoc:
    doc = capture_1_4(fixture("android_chrome"))
    for o in doc["observations"]:
        if o["category"] == "capabilities" and o["name"] in values:
            o["value"] = values[o["name"]]
    return DeviceSnapshotDoc.model_validate(doc)


def test_the_report_compares_what_a_page_can_tell():
    e = env(**ANDROID)
    d = session()
    want = predicted_sensors(emulation.sensors(e))
    assert sensor_shape(d.value("capabilities", "sensors")) == want
    assert _same(row("capabilities.sensors", want), observed(d, row("capabilities.sensors", want)), d, e, "", None)
    # a percent may pass while the session runs; the times are present or Infinity
    bat = {"charging": False, "level": 0.48, "charging_time": False, "discharging_time": False}
    r = row("capabilities.battery", bat)
    assert _same(r, observed(d, r), d, e, "", None)
    assert not _same(row("capabilities.battery", {**bat, "level": 0.6}), observed(d, r), d, e, "", None)
    # the voices in order: the first is the default
    voices = [{"name": "English United States", "lang": "en-US", "local": True},
              {"name": "Deutsch Deutschland", "lang": "de-DE", "local": True}]  # fmt: skip
    r = row("capabilities.speech_voices", voices)
    assert _same(r, observed(d, r), d, e, "", None)
    assert not _same(row("capabilities.speech_voices", voices[::-1]), observed(d, r), d, e, "", None)
    # WebAuthn: the class's answers leave the computed capabilities to Chromium
    r = row("capabilities.webauthn", {"uvpaa": True, "conditional": True, "capabilities": None})
    assert _same(r, observed(d, r), d, e, "", None)
    # cameras: the session's one camera (another name than the device's) shows the device's front facing
    cams = [{"kind": "videoinput", "label": "LDS Webcam", "facing": "user"}]
    r = row("capabilities.media_devices", "user")
    assert observed(session(media_devices=cams), r) == "user" and _same(r, "user", d, e, "", None)
    assert not _same(row("capabilities.media_devices", "environment"), "user", d, e, "", None)
    assert observed(d, r) is None  # no names: nothing observed


async def test_a_stream_microphone_and_the_output_format_need_no_pulseaudio(api, container, tmp_path):
    """Patch 0068: a stream microphone is the ring the runtime host feeds (no PulseAudio server), the output format
    goes to the engine ("output"); without a microphone the engine still lists only the speakers; a build with 0066
    alone keeps the profile's PulseAudio server for both."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    stream = {"microphone": "virtual", "microphone_source": {"kind": "stream", "url": "https://radio.example/live"},
              "microphone_label": "Microphone Array", "speakers_label": "Speakers (Realtek)"}  # fmt: skip
    out = {"sample_rate": 44100, "channels": 2}

    async def spec(features: list[str], media: dict):
        build = await fake_build(container, tmp_path, features)
        body = {"name": "s", "browser_build_id": build, "media": media,
                "environment": schema_env(**WINDOWS, audio_output=out)}  # fmt: skip
        p = (await api.post("/profiles", json=body)).json()
        s, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
        devices = next((doc_of(a.split("=", 1)[1]) for a in s.args if a.startswith("--lds-audio-devices=")), None)
        return devices, s.audio

    devices, audio = await spec(["audio_devices", "audio_live"], stream)
    assert devices["inputs"] == [{"name": "Microphone Array", "live": audio["ring"]}]
    assert devices["outputs"] == ["Speakers (Realtek)"] and devices["output"] == out
    assert audio["ring"].endswith("mic.ring") and audio["microphone_source"]["kind"] == "stream"
    devices, audio = await spec(["audio_devices", "audio_live"], {})
    assert (devices["inputs"], devices["outputs"], devices["output"], audio) == ([], ["Speakers"], out, None)
    devices, audio = await spec(["audio_devices"], stream)  # 0066 alone: PulseAudio for the stream
    assert devices is None and audio["microphone_source"]["kind"] == "stream" and "ring" not in audio


async def test_a_virtual_microphone_without_an_output_format_gets_its_pulseaudio_one(api, container, tmp_path):
    """Patch 0068 and no audio_output: the engine gets the format the profile's PulseAudio server had (the
    microphone's rate in stereo), not this host's default output (Chromium's 44100 Hz without a sound device)."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    tone = {"microphone": "virtual", "microphone_source": {"kind": "tone", "frequency": 440}}
    for rate in (48000, 44100):
        build = await fake_build(container, tmp_path, ["audio_devices", "audio_live"])
        body = {"name": "s", "browser_build_id": build, "media": {**tone, "sample_rate": rate},
                "environment": schema_env(**WINDOWS)}  # fmt: skip
        p = (await api.post("/profiles", json=body)).json()
        s, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
        devices = next(doc_of(a.split("=", 1)[1]) for a in s.args if a.startswith("--lds-audio-devices="))
        assert devices["output"] == {"sample_rate": rate, "channels": 2}, devices
