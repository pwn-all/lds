"""A profile's media devices, audio output and Widevine without a browser (fingerprint comparison media_devices-1, -3,
-4, -5, -3; live run 10-12): no device of this machine without the profile's own, a template's device class
(a Windows laptop's, a MacBook Pro's), groupId classes and Windows's communications entries (patch 0085), the device's
outputLatency, AV1 in hardware by GPU, Widevine for Google Chrome on its own OS, WebRTC codecs lowered to a capture's
(patch 0087), realtime audio noise (patch 0086, WebKit 0077) and a file camera through the live ring (0069)."""

import asyncio
import contextlib
import json
import sys
import wave
from types import SimpleNamespace

import pytest

from lds.devicelab.resolve import webrtc_video_codecs
from lds.devicelab.sessions import device_microphone
from lds.media.audio import audio_devices_switch
from lds.runtime import webkit
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.unit.test_device_surfaces import ALL, WINDOWS, doc_of, env, fixture, plan

MAC = {"user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/158.0.0.0 Safari/537.36", "client_hints": {"platform": "macOS", "brand": "Google Chrome"},
       "platform": "MacIntel"}  # fmt: skip
M4 = "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)"
# a template profile's protections (NEW_PROFILE_ENV) and Widevine with its switch
NEW_PROFILE = sorted(emulation.NATIVE_FEATURES - {"video_devices"})


def lds_args(spec) -> dict:
    """The --lds-* switches, on the command line or in the switches file (a build with switches_file_long)."""
    return {**{a.partition("=")[0]: a.partition("=")[2] for a in spec.args if a.startswith("--lds-")},
            **{f"--{k}": v for k, v in spec.file_switches.items()}}  # fmt: skip


def test_the_class_decodes_av1_in_hardware_where_its_gpu_does():
    """A Mac of the M4 class (and M3 on, Intel Xe, RTX 30 on) answers AV1 hardware and powerEfficient, as a
    MacBook Air M4 does; an M1 and an unknown GPU keep the class's H.264, HEVC and VP9."""
    for renderer, av1 in ((M4, True), ("ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)", False),
                          ("ANGLE (Intel, Vulkan 1.3.289 (Intel(R) Xe Graphics (TGL GT2) (0x00009A49)), Intel "
                           "open-source Mesa driver)", True),
                          ("ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)", True),
                          ("ANGLE (NVIDIA, NVIDIA GeForce GTX 1060 Direct3D11 vs_5_0 ps_5_0, D3D11)", False)):  # fmt: skip
        caps = emulation.media_caps(env(**MAC, webgl_identity={"mode": "device", "unmasked_renderer": renderer}))
        assert caps is not None and ("av1" in caps) is av1, renderer
        if av1:
            assert (caps["av1"].hardware, caps["av1"].power_efficient) == (True, True)
    assert set(emulation.media_caps(env(**MAC)) or {}) == {"h264", "hevc", "vp9"}  # masked before launch: no strings


def test_the_audio_devices_switch_carries_groups_communications_and_latencies():
    doc = doc_of(audio_devices_switch(
        [("Microphone Array (Realtek(R) Audio)", "/m.wav"), ("Headset", "/m.wav")],
        ["Speakers (Realtek(R) Audio)"], 48000, 1, default_named=True,
        output={"sample_rate": 48000, "channels": 2, "buffer_frames": 480, "output_latency": 0.04},
        groups={"Microphone Array (Realtek(R) Audio)": 0, "Speakers (Realtek(R) Audio)": 0}, communications=True,
        input_latency=(0.002666, 0.085333)).split("=", 1)[1])  # fmt: skip
    assert doc["inputs"] == [{"name": "Microphone Array (Realtek(R) Audio)", "file": "/m.wav", "group": "0"},
                             {"name": "Headset", "file": "/m.wav"}]  # fmt: skip
    assert doc["outputs"] == [{"name": "Speakers (Realtek(R) Audio)", "group": "0"}]
    assert doc["communications"] is True and doc["input_latency"] == [128, 4096]
    assert doc["output"] == {"sample_rate": 48000, "channels": 2, "latency": 0.04}
    plain = doc_of(audio_devices_switch([], ["Speakers"], 48000, 1, default_named=False).split("=", 1)[1])
    assert set(plain) == {"inputs", "outputs", "sample_rate", "channels", "default_named"}  # an older build's keys


async def test_a_profile_without_devices_of_its_own_lists_none_of_this_machines(api, container, tmp_path):
    """media_devices-1: no camera and no microphone: the engine lists none (0065's empty list, 0066's empty inputs and
    the speakers by the profile's name), on every OS; the output format silent in the engine (0068)."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    build = await fake_build(container, tmp_path, ["file_cameras", "audio_devices", "audio_live"])
    body = {"name": "n", "browser_build_id": build,
            "environment": schema_env(audio_output={"sample_rate": 44100, "channels": 2})}  # fmt: skip
    p = (await api.post("/profiles", json=body)).json()
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "--lds-file-cameras=" in spec.args  # no camera at all, never this machine's
    devices = doc_of(lds_args(spec)["--lds-audio-devices"])
    assert devices["inputs"] == [] and devices["outputs"] == ["Speakers"]
    assert devices["output"] == {"sample_rate": 44100, "channels": 2}  # no latency key: a build without 0085
    old = await fake_build(container, tmp_path, ["audio_devices"])  # no 0068 either: still no microphone of the host
    body = {"name": "o", "browser_build_id": old, "environment": schema_env()}
    q = (await api.post("/profiles", json=body)).json()
    spec, _ = await container.browsers._build_spec(await container.profiles.get(q["id"]))
    assert doc_of(lds_args(spec)["--lds-audio-devices"])["inputs"] == [] and "--lds-file-cameras" not in lds_args(spec)


async def test_the_windows_template_lists_a_windows_laptops_devices(api, container, tmp_path, monkeypatch):
    """The desktop-windows template's profile has a Windows laptop's camera (black, facing the user),
    Realtek's microphone (silent) and speakers in one groupId class with Chrome on Windows's communications entries
    (0085), Chrome on Windows's output (48 kHz stereo, 480 frames, outputLatency 0.04) and protected content blocked
   , the Widevine component kept as in Chrome."""
    from tests.network.test_network_protections import fake_build

    build = await fake_build(container, tmp_path, [*NEW_PROFILE, "file_cameras", "audio_devices", "audio_live",
                                                   "audio_device_groups", "audio_output_latency"])  # fmt: skip
    software = {"gpu.hardware": False, "gpu.unmasked_vendor": None, "gpu.unmasked_renderer": None}
    monkeypatch.setattr(container.browsers, "host_gpu", lambda _b, *_where: asyncio.sleep(0, software))  # a masked bucket
    body = {"name": "w", "browser_build_id": build, "template_id": "desktop-windows"}
    p = (await api.post("/profiles", json=body)).json()
    assert p["environment"]["class_devices"] is True and p["environment"].get("enable_widevine") is None
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    args = lds_args(spec)
    cams = doc_of(args["--lds-file-cameras"])
    assert cams == [{"file": str(emulation_camera()), "name": "Integrated Camera", "model": "5986:2137",
                     "facing": "user"}]  # fmt: skip
    devices = doc_of(args["--lds-audio-devices"])
    assert [i["name"] for i in devices["inputs"]] == ["Microphone Array (Realtek(R) Audio)"]
    assert devices["inputs"][0]["group"] == "0" and devices["outputs"] == [{"name": "Speakers (Realtek(R) Audio)",
                                                                            "group": "0"}]  # fmt: skip
    assert devices["communications"] is True and devices["output"]["latency"] == 0.04
    with wave.open(devices["inputs"][0]["file"]) as w:  # a second of digital silence, no ffmpeg needed
        assert (w.getframerate(), w.getnchannels(), w.readframes(10)) == (48000, 1, bytes(20))
    assert "--audio-buffer-size=480" in spec.args
    assert "--lds-widevine" in spec.args and spec.prefs["webkit"]["webprefs"]["encrypted_media_enabled"] is False


def emulation_camera():
    from lds.media.cameras.manager import CLASS_CAMERA

    assert CLASS_CAMERA.is_file() and CLASS_CAMERA.read_bytes()[:2] == b"\xff\xd8"  # one JPEG frame
    return CLASS_CAMERA


async def test_the_macos_template_names_a_macbook_pros_devices_in_the_profiles_language(api, container, tmp_path):
    from tests.network.test_network_protections import fake_build

    build = await fake_build(container, tmp_path, [*NEW_PROFILE, "file_cameras", "audio_devices", "audio_live",
                                                   "audio_device_groups"])  # fmt: skip
    body = {"name": "m", "browser_build_id": build, "template_id": "desktop-macos"}
    p = (await api.post("/profiles", json=body)).json()
    await api.patch(f"/profiles/{p['id']}", json={"environment": {**p["environment"], "follow_exit": False,
                                                                  "locale": "de-DE", "languages": ["de-DE", "de"]}})
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    args = lds_args(spec)
    cam = doc_of(args["--lds-file-cameras"])[0]
    assert cam["model"] == "0000:0001" and "facing" not in cam and cam["name"] == "MacBook\u00a0Pro-Kamera"  # Apple's NBSP
    devices = doc_of(args["--lds-audio-devices"])
    assert devices["inputs"][0]["name"].replace("\u00a0", " ") == "MacBook Pro-Mikrofon (Built-in)"  # macOS's German
    assert [o.replace("\u00a0", " ") for o in devices["outputs"]] == ["MacBook Pro-Lautsprecher (Built-in)"]
    assert "communications" not in devices


def test_webrtc_codecs_come_from_the_capture_without_the_engines_own():
    seen = {"sender.video": {"codecs": [{"mime_type": "video/H264", "sdp_fmtp_line": "profile-level-id=42e01f"},
                                        {"mime_type": "video/rtx", "sdp_fmtp_line": None},
                                        {"mime_type": "video/VP8", "sdp_fmtp_line": None}]},
            "receiver.video": {"codecs": [{"mime_type": "video/AV1", "sdp_fmtp_line": "profile=0"},
                                          {"mime_type": "video/flexfec-03", "sdp_fmtp_line": "repair-window=1"}]}}
    want = {"send": [["H264", "profile-level-id=42e01f"], ["VP8", ""]], "receive": [["AV1", "profile=0"]]}
    assert webrtc_video_codecs(seen) == want
    assert webrtc_video_codecs({"sender.video": {}}) is None and webrtc_video_codecs(None) is None
    flags = emulation.platform_media_flags(env(webrtc_codecs=want), frozenset({"webrtc_codecs"}))
    assert doc_of(next(f for f in flags if f.startswith("--lds-webrtc-codecs=")).split("=", 1)[1]) == want
    assert not [f for f in emulation.platform_media_flags(env(webrtc_codecs=want), frozenset())
                if f.startswith("--lds-webrtc-codecs")]  # fmt: skip
    assert "lds-webrtc-codecs" in emulation.LONG_FILE_SWITCHES  # off the command line


def test_device_lab_plans_widevine_av1_and_webrtc_codecs_from_the_class_and_capture():
    """A Mac capture without EME on a Mac host: Google Chrome's Widevine (the class); its M4 decodes AV1 in hardware;
    the capture's WebRTC codecs reach the session (patch 0087)."""
    doc = fixture("windows_chrome_nvidia")
    doc["observations"] = [o for o in doc["observations"] if o["name"] not in ("eme", "media_caps")]
    for o in doc["observations"]:
        if o["name"] == "webgl.unmasked_renderer":
            o["value"] = "ANGLE (NVIDIA, NVIDIA GeForce RTX 4070 Direct3D11 vs_5_0 ps_5_0, D3D11)"
    doc["observations"].append({"category": "capabilities", "name": "webrtc_codecs", "status": "available",
                                "source": "RTCRtpSender.getCapabilities", "method": "api",
                                "value": {"sender.video": {"codecs": [{"mime_type": "video/VP8"}]},
                                          "receiver.video": {"codecs": [{"mime_type": "video/VP9",
                                                                         "sdp_fmtp_line": "profile-id=0"}]}}})
    r, rows = plan(doc, ALL | {"webrtc_codecs"})
    assert r.env is not None and r.env.webrtc_codecs == {"send": [("VP8", "")], "receive": [("VP9", "profile-id=0")]}
    caps = rows["capabilities.media_caps"].requested
    assert caps["av1"]["hardware"] is True  # the RTX 4070's decoder (the class: emulation.AV1_GPU)
    # the launch flag is the row's, with WebGL off (plan(): no webgl_identity in the session)
    flag = next(f for f in emulation.platform_media_flags(r.env, ALL) if f.startswith("--lds-media-caps="))
    sent = doc_of(flag.split("=", 1)[1])
    assert {c: dict(zip(("smooth", "power_efficient", "hardware"), x, strict=True)) for c, x in sent.items()} == {
        c: {k: v for k, v in x.items() if k != "supported"} for c, x in caps.items() if c in sent
    }
    assert {c for c, x in caps.items() if x["hardware"]} <= set(sent)
    eme = rows["capabilities.eme"]  # not captured: protected content blocked, the session checked for it
    assert (eme.plan, eme.requested["org.w3.clearkey"], eme.requested["com.widevine.alpha"]) == ("APPLY", [""], None)
    assert r.env.enable_widevine is None


def test_device_lab_blocks_protected_content_where_the_device_had_widevine():
    """A Windows capture with Widevine, on a Windows host: protected content blocked all the same
    (Chrome's own setting), an INFO row saying the device had it and how a new profile allows it."""
    from lds.devicelab.resolve import EME_BLOCKED, HostInfo, resolve
    from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate

    doc = fixture("windows_chrome_nvidia")
    doc["observations"] = [o for o in doc["observations"] if o["name"] != "eme"]
    doc["observations"].append({"category": "capabilities", "name": "eme", "status": "available", "method": "api",
                                "source": "requestMediaKeySystemAccess",
                                "value": {"com.widevine.alpha": ["SW_SECURE_CRYPTO", "SW_SECURE_DECODE"],
                                          "org.w3.clearkey": [""]}})  # fmt: skip
    profile = LabProfileCreate.model_validate({"name": "p", "source_snapshot_id": "s",
                                               "configuration_settings": {"noise_seed": "0" * 32}})  # fmt: skip
    win = HostInfo(host_os="windows", build={"id": "b", "version": "157.0.8103.78", "major": 157,
                                             "features": sorted(ALL)}, pulseaudio=True, font_families=set())  # fmt: skip
    r = resolve(profile, {"s": DeviceSnapshotDoc.model_validate(doc)}, win)
    eme = next(x for x in r.rows if x.parameter == "capabilities.eme")
    assert r.env is not None and r.env.enable_widevine is None
    assert eme.plan == "INFO" and eme.reason.startswith(EME_BLOCKED) and "SW_SECURE_DECODE" in eme.reason
    assert eme.requested == {"com.widevine.alpha": None, "org.w3.clearkey": [""]}


def test_device_lab_gives_the_microphone_its_groups_and_latency():
    doc = fixture("android_chrome")
    for o in doc["observations"]:
        if o["name"] == "media_devices":
            o["value"] = [{"kind": "audioinput", "label": "Default", "group": 0},
                          {"kind": "audioinput", "label": "Speakerphone", "group": 0},
                          {"kind": "audiooutput", "label": "Speaker", "group": 0}]  # fmt: skip
    doc["observations"].append({"category": "capabilities", "name": "microphone_modes", "status": "available",
                                "source": "getUserMedia", "method": "api",
                                "value": {"capabilities": {"latency": {"min": 0.02, "max": 0.04}}}})
    from lds.devicelab.schemas import DeviceSnapshotDoc

    mic = device_microphone(DeviceSnapshotDoc.model_validate(doc), None, True)
    assert mic is not None and mic["microphone_latency"] == [0.02, 0.04]
    assert mic["device_groups"] == {"Speakerphone": 0}  # Chrome on Android names no speaker (the default only)


def test_webkit_gets_the_output_latency_and_the_capture_groups():
    out = webkit.engine_env({"audio_output": {"sample_rate": 48000, "channels": 2, "output_latency": 0.04}},
                            features={"audio_sample_rate", "audio_output_latency"})
    assert out["LDS_AUDIO_OUTPUT_LATENCY"] == "0.04"
    assert "LDS_AUDIO_OUTPUT_LATENCY" not in webkit.engine_env(
        {"audio_output": {"sample_rate": 48000, "channels": 2, "output_latency": 0.04}}, features={"audio_sample_rate"})
    device = {"capture_devices": [("microphone", "Built-in Microphone", ""), ("speaker", "Built-in Speakers", "")],
              "capture_groups": {"Built-in Microphone": 0, "Built-in Speakers": 0}}
    env_out = webkit.device_env(device, {"capture_files", "capture_speakers", "capture_groups"})
    listed = json.loads(__import__("base64").b64decode(env_out["LDS_CAPTURE_LIST"]))
    assert [x.get("group") for x in listed] == ["0", "0"]
    plain = json.loads(__import__("base64").b64decode(webkit.device_env(device, {"capture_files", "capture_speakers"})
                                                     ["LDS_CAPTURE_LIST"]))  # fmt: skip
    assert all("group" not in x for x in plain)  # a library without 0075


async def test_realtime_audio_noise_fails_closed_on_an_older_build(api, container, tmp_path):
    """noise_surfaces audio_realtime needs feature noise_audio_realtime (0086): an older build would refuse
    the value at startup, so the profile does not start."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    for features, ok in ((["profile_noise", "noise_surfaces"], False),
                         (["profile_noise", "noise_surfaces", "noise_audio_realtime"], True)):  # fmt: skip
        build = await fake_build(container, tmp_path, features)
        e = schema_env(noise="profile", noise_seed="0123456789abcdef0123456789abcdef",
                       noise_surfaces=["canvas", "audio", "audio_realtime"])  # fmt: skip
        p = (await api.post("/profiles", json={"name": "r", "browser_build_id": build, "environment": e})).json()
        if ok:
            spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
            assert "--lds-noise-surfaces=canvas,audio,audio_realtime" in spec.args
        else:
            with pytest.raises(Exception) as err:
                await container.browsers._build_spec(await container.profiles.get(p["id"]))
            assert getattr(err.value, "code", "") == "noise_realtime_unsupported"


async def test_a_file_camera_plays_through_the_live_ring_on_a_build_with_0069(container, monkeypatch, tmp_path):
    """media_devices-5: a photo or video camera is fed into 0069's ring as a stream is, so an edit reaches a running
    track (apply_live); a build without 0069 still gets the rendered clip."""
    cams = container.browsers.camera_flags
    started: list[str] = []

    async def start_ring(camera_id, body):
        started.append(camera_id)
        cams.feeds[camera_id] = SimpleNamespace(ring=object())
        await cams._set(camera_id, status="running", device_path=str(tmp_path / "feed.ring"))

    async def render(camera_id, body):
        return tmp_path / "feed.mjpeg"

    monkeypatch.setattr(cams, "_start_ring", start_ring)
    monkeypatch.setattr(cams, "_render_fake", render)
    from lds.schemas.camera import CameraBody

    photo = tmp_path / "me.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xd9")
    cam = await cams.create(CameraBody(name="c", backend="chromium_fake_capture",
                                       source={"kind": "image", "path": str(photo)}), "t")  # fmt: skip
    profile = SimpleNamespace(camera_id=cam.id)
    live = await cams.chromium_flags(profile, file_cameras=True, live=True, label="Cam")
    assert started == [cam.id] and doc_of(live[0].split("=", 1)[1])[0]["file"].endswith("feed.ring")
    assert cams._sources[cam.id] == (str(photo), photo.stat().st_mtime)  # saved over in place: _watch_sources sees it
    again = await cams.chromium_flags(profile, file_cameras=True, live=True, label="Cam")
    assert started == [cam.id] and again == live  # the running ring is reused
    old = await cams.chromium_flags(profile, file_cameras=True, live=False, label="Cam")
    assert doc_of(old[0].split("=", 1)[1])[0]["file"].endswith("feed.mjpeg")  # no 0069: the clip
    # no profile runs on it any more: the feeder stops (stop() terminates it), the next launch feeds it again
    stopped: list[str] = []

    async def stop(camera_id, actor="system"):
        stopped.append(camera_id)
        cams.feeds.pop(camera_id, None)
        await cams._set(camera_id, status="stopped")

    monkeypatch.setattr(cams, "stop", stop)
    await cams.release(cam.id)
    assert stopped == [cam.id]
    await cams.chromium_flags(profile, file_cameras=True, live=True, label="Cam")
    assert started == [cam.id, cam.id]
    # a photo deleted meanwhile: source_missing, as start() says, not ffmpeg's error
    cams.feeds.pop(cam.id)
    photo.unlink()
    from lds.core.errors import LdsError

    with pytest.raises(LdsError) as e:
        await cams.chromium_flags(profile, file_cameras=True, live=True, label="Cam")
    assert e.value.code == "source_missing" and started == [cam.id, cam.id]


async def test_a_feeder_that_ignores_sigterm_is_killed_at_once_even_when_the_stop_is_cancelled():
    """media_devices-5 on macOS: its ffmpeg 7.1.1 ignores SIGTERM; a photo edit, a stop or a cancelled release must not
    wait 5 s for it or leave it running."""
    from lds.media.cameras.manager import CameraVirtualizationManager, _Feed

    ignore = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"
    for cancel in (False, True):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", ignore, stdout=asyncio.subprocess.PIPE)
        assert proc.stdout is not None and await proc.stdout.readline()  # the handler is set
        t0 = asyncio.get_running_loop().time()
        stop = asyncio.create_task(CameraVirtualizationManager._terminate(_Feed(proc)))
        if cancel:
            await asyncio.sleep(0)  # the stop has begun, then its task is cancelled (loop or service shutdown)
            stop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stop
        assert await asyncio.wait_for(proc.wait(), 2) is not None and asyncio.get_running_loop().time() - t0 < 2


def test_device_lab_applies_the_devices_output_latency_within_one_step():
    """a capture's outputLatency of a running context (Windows Chrome's 0.04) is the profile's on a build with
    patch 0085, compared within Chrome's 8 ms step; without the feature the row stays INFO and nothing is passed."""
    from lds.devicelab.report import _same
    from lds.devicelab.resolve import resolve
    from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
    from tests.unit.test_device_surfaces import host

    profile = LabProfileCreate.model_validate({"name": "p", "source_snapshot_id": "s",
                                               "enabled_adapters": {"webgl": False, "fonts": False},
                                               "configuration_settings": {"noise_seed": "0" * 32}})  # fmt: skip
    d = DeviceSnapshotDoc.model_validate(fixture("windows_chrome_nvidia"))
    r = resolve(profile, {"s": d}, host(ALL))
    row = next(x for x in r.rows if x.parameter == "audio.output_latency")
    assert r.env is not None and r.env.audio_output is not None and r.env.audio_output.output_latency == 0.04
    assert (row.plan, row.requested) == ("APPLY", 0.04), row
    old = resolve(profile, {"s": d}, host(ALL - {"audio_output_latency"}))
    assert old.env is not None and old.env.audio_output is not None and old.env.audio_output.output_latency is None
    assert next(x for x in old.rows if x.parameter == "audio.output_latency").plan == "INFO"
    want = ExpectedRow(adapter="audio", parameter="audio.output_latency", source=0.04, requested=0.04, plan="APPLY")
    assert _same(want, 0.048, d, r.env, "158.0.8127.88", None)  # one 8 ms step
    assert not _same(want, 0.016, d, r.env, "158.0.8127.88", None)  # three 8 ms steps off: not the device's
    # a collector before 1.12.2 read Chrome's 0 right after new AudioContext(): INFO, and the row says why
    raw = fixture("windows_chrome_nvidia")
    for o in raw["observations"]:
        if o["name"] == "output_latency":
            o["value"] = 0
    zero = resolve(profile, {"s": DeviceSnapshotDoc.model_validate(raw)}, host(ALL))
    row0 = next(x for x in zero.rows if x.parameter == "audio.output_latency")
    assert row0.plan == "INFO" and "1.12.2" in row0.reason and "WebKit 0025" not in row0.reason, row0
    # a page that never ran the context (no tap, the microphone not allowed): the capture's own note, no version
    for o in raw["observations"]:
        if o["name"] == "output_latency":
            o.update(status="unavailable", value=None, note="the context did not run (no user gesture)")
    off = resolve(profile, {"s": DeviceSnapshotDoc.model_validate(raw)}, host(ALL))
    row1 = next(x for x in off.rows if x.parameter == "audio.output_latency")
    assert row1.plan == "INFO" and "no user gesture" in row1.reason and "1.12.2" not in row1.reason, row1


async def test_host_device_cameras_are_linux_only(container, monkeypatch):
    from lds.core.errors import LdsError
    from lds.media.cameras import manager as cam_mod
    from lds.schemas.camera import CameraBody

    monkeypatch.setattr(cam_mod, "sys", SimpleNamespace(platform="win32"))  # this module's view only
    body = CameraBody(name="h", backend="host_device", source={"kind": "v4l2_device", "device": "/dev/video0"})
    with pytest.raises(LdsError) as e:
        container.browsers.camera_flags._check_backend(body)
    assert e.value.code == "platform_unsupported" and "host_device" not in (e.value.hint or "")
    caps = {c["feature"]: c for c in await container.browsers.camera_flags.capabilities()}
    assert caps["camera.host_device"]["status"] == "PLATFORM UNSUPPORTED"
    assert asyncio.iscoroutinefunction(container.browsers.camera_flags.capabilities)


def test_environment_defaults_leave_widevine_and_class_devices_to_the_profile():
    e = BrowserEnvironmentConfig()
    assert e.enable_widevine is None and e.class_devices is False
    assert emulation.class_devices(env(**WINDOWS)) is None  # off unless a template or the person turns it on
    assert emulation.class_devices(env(**WINDOWS, class_devices=True))["speakers"] == "Speakers (Realtek(R) Audio)"
    assert emulation.class_devices(env(class_devices=True)) is None  # Linux: no class of laptop devices
