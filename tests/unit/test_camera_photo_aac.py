"""The device's camera from its capture (page 7: getUserMedia's default, the ImageCapture state),
MediaRecorder's AAC by the identity's OS, the Android microphone's echo modes and channels, and ffmpeg found on
every OS. The cameras and microphone are a MacBook Air M4's and a Pixel 9a's."""

import base64
import json
import os
import sys
from pathlib import Path

from lds.core.errors import LdsError
from lds.devicelab.resolve import HostInfo, camera_modes, camera_photos, media_types_view, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.schemas.environment import BrowserEnvironmentConfig

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
MAC = "Камера MacBook Air (0000:0001)"
CAPS_MAC = {"aspectRatio": {"max": 1920, "min": 0.0005208333333333333}, "facingMode": [],
            "frameRate": {"max": 30, "min": 0}, "height": {"max": 1920, "min": 1},
            "resizeMode": ["none", "crop-and-scale"], "width": {"max": 1920, "min": 1}}  # fmt: skip


def ladder(*steps):
    return [{"settings": {"width": w, "height": h, "frameRate": f, "resizeMode": r}} for w, h, f, r in steps]


MAC_MODES = {"main": {"label": MAC, "settings": {"width": 1280, "height": 720, "frameRate": 30, "resizeMode": "none"},
                      "capabilities": CAPS_MAC,
                      "ladder": ladder((640, 480, 30, "none"), (1280, 720, 30, "none"), (1920, 1080, 30, "none"),
                                       (1760, 1328, 30, "none"), (1080, 1920, 30, "none"))},
             "cameras": [{"label": MAC, "same_as_main": True}]}  # fmt: skip
MAC_DEFAULT = {"label": MAC, "same_as_main": True, "capabilities": CAPS_MAC,
               "settings": {"width": 640, "height": 480, "frameRate": 30, "resizeMode": "none"},
               "photo": {"capabilities": {"redEyeReduction": "never", "imageHeight": {"min": 480, "max": 480, "step": 0},
                                          "imageWidth": {"min": 640, "max": 640, "step": 0}},
                         "settings": {"imageHeight": 480, "imageWidth": 640}}}  # fmt: skip
FRONT = "camera 1, facing front"
BACK = "camera 0, facing back"
CAPS_FRONT = {"width": {"max": 4208, "min": 1}, "height": {"max": 3072, "min": 1}, "frameRate": {"max": 60, "min": 0},
              "colorTemperature": {"max": 7000, "min": 2850, "step": 50}, "exposureMode": ["continuous", "manual"],
              "exposureCompensation": {"max": 4, "min": -4, "step": 0.1666666716337204},
              "exposureTime": {"max": 10000.07525, "min": 0.12428, "step": 0.1}, "facingMode": ["user"],
              "focusDistance": {"max": 9223372036854776000, "min": 0, "step": 0.009999999776482582},
              "focusMode": ["manual"], "iso": {"max": 5714, "min": 45, "step": 1},
              "resizeMode": ["none", "crop-and-scale"], "whiteBalanceMode": ["continuous", "manual"],
              "zoom": {"max": 10, "min": 1, "step": 0.1}}  # fmt: skip
SET_FRONT = {"colorTemperature": 0, "exposureCompensation": 0, "exposureMode": "continuous", "exposureTime": 83.26175,
             "facingMode": "user", "focusDistance": 0, "focusMode": "continuous", "iso": 100,
             "whiteBalanceMode": "continuous", "zoom": 1}  # fmt: skip
PIXEL_MODES = {
    "main": {"label": FRONT, "capabilities": CAPS_FRONT,
             "settings": {**SET_FRONT, "width": 1280, "height": 720, "frameRate": 30, "resizeMode": "crop-and-scale"},
             "ladder": ladder((640, 480, 60, "crop-and-scale"), (1280, 720, 60, "none"), (1920, 1080, 60, "none"),
                              (1920, 1080, 60, "none"), (3840, 2160, 30, "none"))},
    "cameras": [{"label": FRONT, "same_as_main": True}, {
        "label": BACK, "settings": {"width": 640, "height": 480, "frameRate": 30, "resizeMode": "none", "torch": False,
                                    "exposureMode": "continuous", "iso": 100, "zoom": 1},
        "capabilities": {"width": {"max": 4000, "min": 1}, "height": {"max": 3000, "min": 1},
                         "frameRate": {"max": 60, "min": 0}, "exposureMode": ["continuous", "manual"],
                         "iso": {"max": 7276, "min": 29, "step": 1}, "torch": True,
                         "zoom": {"max": 8, "min": 1, "step": 0.1}},
        "photo": {"capabilities": {"redEyeReduction": "controllable", "imageHeight": {"min": 1080, "max": 3000, "step": 1},
                                   "imageWidth": {"min": 1920, "max": 4000, "step": 1},
                                   "fillLightMode": ["off", "auto", "flash"]},
                  "settings": {"imageHeight": 480, "imageWidth": 640}}}]}  # fmt: skip
PIXEL_DEFAULT = {"label": FRONT, "same_as_main": True, "capabilities": CAPS_FRONT,
                 "settings": {**SET_FRONT, "width": 640, "height": 480, "frameRate": 30, "resizeMode": "none"},
                 "photo": {"capabilities": {"redEyeReduction": "never",
                                            "imageHeight": {"min": 1080, "max": 3072, "step": 1},
                                            "imageWidth": {"min": 1920, "max": 4208, "step": 1}},
                           "settings": {"imageHeight": 480, "imageWidth": 640}}}  # fmt: skip


def test_getusermedias_default_comes_first_and_a_scaled_or_faster_mode_is_kept_apart():
    """Chrome's getUserMedia({video: true}) takes the native mode nearest 640x480 at 30 fps: the Pixel's front camera
    offered none (its main settings were scaled, its 640x480 at 60 too), so LDS gave 1280x720; camera_default's mode
    is now the first. The back camera's top rate is a mode of its own, its default stays 30 fps; a MacBook's ladder
    quirks (2560x1440 gave 1760x1328, 3840x2160 gave 1080x1920) stay its modes."""
    pixel = camera_modes(PIXEL_MODES, "android", PIXEL_DEFAULT)
    assert pixel[FRONT]["modes"] == [[640, 480, 30], [1280, 720, 60], [1920, 1080, 60], [3840, 2160, 30],
                                     [1280, 960, 30], [4208, 3072, 30]]  # fmt: skip
    assert pixel[BACK]["modes"] == [[640, 480, 30], [4000, 3000, 30], [640, 480, 60]]
    before = camera_modes(PIXEL_MODES, "android")[FRONT]["modes"]
    assert [640, 480, 30] not in before  # the root cause: Chrome then picked 1280x720
    mac = camera_modes(MAC_MODES, "macos", MAC_DEFAULT)[MAC]["modes"]
    assert mac == [[640, 480, 30], [1280, 720, 30], [1920, 1080, 30], [1760, 1328, 30], [1080, 1920, 30]]


def blink_answer(modes, ideal=None):
    """Blink's pick among a camera's formats (media_stream_constraints_util_video_device.cc: fitness, then
    NativeFitness, then the distance to 640x480@30) for ideal (width, height, frameRate): [w, h, fps, resizeMode]."""

    def d(a, b):
        return abs(a - b) / max(a, b)

    best = None
    for w, h, fr in modes:
        if ideal is None:
            key, answer = [0, 0, (h - 480) ** 2 + (w - 640) ** 2, d(fr, 30)], [w, h, fr, "none"]
        else:
            iw, ih, ifr = ideal
            fps = min(ifr, fr)
            scaled, native = d(min(ih, h), ih) + d(min(iw, w), iw) + d(fps, ifr), d(h, ih) + d(w, iw) + d(fps, ifr)
            answer = [min(iw, w), min(ih, h), fps, "crop-and-scale"] if scaled < native else [w, h, fps, "none"]
            key = [min(scaled, native), d(w, iw) + d(h, ih) + d(fr, min(ifr, fr)), (h - 480) ** 2 + (w - 640) ** 2]
        if best is None or key < best[0]:
            best = (key, answer)
    return best[1]


def test_a_first_open_scaled_beside_a_faster_native_size_has_the_slower_4_3_size():
    """A Pixel 9a's first open (1280x720@30 asked) answered crop-and-scale beside its native 1280x720@60.
    Android's Chrome lists each Camera2 size once at its top rate; Blink breaks the fitness tie by the native size and
    rate nearest the ideal: 1280x720@60 is 0.5 off (60 fps for 30), a 1280x960@30 0.25, so that one is cropped. With
    it the file camera answers every request of the capture page as the phone; a camera whose 4:3 sizes run at 60 (a
    Samsung's 1920x1440@60) answered 'none' and gets no such size; a capture without the screen's orientation is
    read upright from its ladder's turned frames."""
    front = camera_modes(PIXEL_MODES, "android", PIXEL_DEFAULT)[FRONT]["modes"]
    asked = [(640, 480), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)]
    assert [blink_answer(front, (w, h, 60)) for w, h in asked] == [
        [s["width"], s["height"], s["frameRate"], s["resizeMode"]] for s in (x["settings"] for x in PIXEL_MODES["main"]["ladder"])]
    assert blink_answer(front, (1280, 720, 30)) == [1280, 720, 30, "crop-and-scale"]
    assert blink_answer([m for m in front if m != [1280, 960, 30]], (1280, 720, 30)) == [1280, 720, 30, "none"]
    assert blink_answer(front) == [640, 480, 30, "none"]
    main = PIXEL_MODES["main"]
    samsung = {**PIXEL_MODES, "main": {**main, "settings": {**main["settings"], "resizeMode": "none"},
                                       "ladder": ladder((640, 480, 60, "none"), (1280, 720, 60, "none"),
                                                        (1920, 1080, 60, "none"), (1920, 1440, 60, "none"))}}  # fmt: skip
    assert [1280, 960, 30] not in camera_modes(samsung, "android")[FRONT]["modes"]
    upright = {**main, "settings": {**main["settings"], "width": 720, "height": 1280},  # collector 1.13.0: no orientation
               "ladder": [{**step, "measured": {"video_width": step["settings"]["height"],
                                                "video_height": step["settings"]["width"]}} for step in main["ladder"]]}  # fmt: skip
    old = camera_modes({**PIXEL_MODES, "main": upright}, "android")[FRONT]["modes"]
    assert [1280, 960, 30] in old and [720, 1280, 30] not in old


def test_the_photo_state_per_camera():
    """Patch 0096's "photo": the Pixel's ranges and modes per facing, its photo sizes; a MacBook's photo is its
    track's size (min equal to max: not passed); Safari has no ImageCapture (no state)."""
    photos = camera_photos(PIXEL_MODES, PIXEL_DEFAULT)
    front, back = photos[FRONT], photos[BACK]
    assert front["capabilities"]["iso"] == {"min": 45, "max": 5714, "step": 1}
    assert front["capabilities"]["focusMode"] == ["manual"] and front["settings"]["focusMode"] == "continuous"
    assert front["settings"]["exposureTime"] == 83.26175 and front["capabilities"]["zoom"]["max"] == 10
    assert front["photo"] == {"redEyeReduction": "never", "imageWidth": {"min": 1920, "max": 4208, "step": 1},
                              "imageHeight": {"min": 1080, "max": 3072, "step": 1}}  # fmt: skip
    assert back["photo"]["redEyeReduction"] == "controllable" and back["photo"]["fillLightMode"] == ["off", "auto",
                                                                                                    "flash"]  # fmt: skip
    assert back["capabilities"]["torch"] is True and back["settings"]["torch"] is False
    assert "width" not in front["capabilities"] and "facingMode" not in front["settings"]  # not ImageCapture's
    assert camera_photos(MAC_MODES, MAC_DEFAULT) == {MAC: {"photo": {"redEyeReduction": "never"}}}
    safari = {**MAC_DEFAULT, "photo": "unsupported"}
    assert camera_photos(MAC_MODES, safari) == {}


def snapshot(observations):
    d = json.loads((FIXTURES / "android_chrome.json").read_text())
    d["observations"] = [o for o in d["observations"] if o["name"] not in {x[0] for x in observations}]
    d["observations"] += [{"category": "capabilities", "name": n, "source": "", "method": "api", "value": v,
                           "status": "available", "note": ""} for n, v in observations]  # fmt: skip
    return DeviceSnapshotDoc.model_validate(d)


def test_the_resolver_reads_the_camera_photo_and_mime_fields_and_adds_their_rows():
    """capabilities.camera_default, camera_photo and media_type_answers: each a row the session's own capture verifies
    (report.observed reads the session's values as the device's), the file camera's formats and photo state."""
    from lds.devicelab import report

    mime = {"hash": "c9955faf2f6aa901", "kept": ["audio/mp4; codecs=\"mp4a.40.2\""], "answers": {}}
    doc = snapshot([("camera_modes", PIXEL_MODES), ("camera_default", PIXEL_DEFAULT), ("media_type_answers", mime)])
    feats = ["user_agent", "client_hints", "camera_formats", "camera_photo", "codecs_deny"]
    host = HostInfo("linux", {"id": "b1", "version": "158.0.8127.88", "major": 158, "features": feats}, True,
                    {"Roboto"}, None, library_families={"Roboto"})  # fmt: skip
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc}, host)
    assert r.env is not None and r.env.camera_formats[FRONT][0] == (640, 480, 30.0)
    assert r.env.camera_photo[BACK]["photo"]["fillLightMode"] == ["off", "auto", "flash"]
    got = {row.parameter: row for row in r.rows}
    assert got["capabilities.camera_default"].requested == {"width": 640, "height": 480, "frameRate": 30}
    assert got["capabilities.media_type_answers"].requested == media_types_view(mime)
    assert got["capabilities.camera_photo"].plan == "APPLY"
    for name in ("camera_default", "camera_photo", "media_type_answers", "camera_modes"):  # the session showed the same
        row = ExpectedRow.model_validate(got[f"capabilities.{name}"].model_dump())
        assert report.observed(doc, row) == row.requested, name


def test_aac_follows_the_identitys_os(monkeypatch):
    """Patch 0097: Chrome's PlatformAudioEncoder (MediaRecorder's mp4a.40.2) on for a Mac, Windows or Android identity
    on Linux with the build's FFmpeg encoder, never for a Linux one; a Mac or Windows host turns it off for a Linux
    identity (its platform's encoder would answer)."""
    from lds.runtime.browser import emulation

    def env(platform):
        ua = {"macOS": "Macintosh; Intel Mac OS X 10_15_7", "Linux": "X11; Linux x86_64",
              "Android": "Linux; Android 16; Pixel 9a"}[platform]  # fmt: skip
        return BrowserEnvironmentConfig(user_agent=f"Mozilla/5.0 ({ua}) AppleWebKit/537.36", platform="x",
                                        client_hints={"platform": platform})  # fmt: skip

    def features_flag(flags, switch):
        return next((f.split("=", 1)[1].split(",") for f in flags if f.startswith(switch + "=")), [])

    monkeypatch.setattr(emulation.sys, "platform", "linux")
    assert "PlatformAudioEncoder" in features_flag(emulation.chromium_flags(env("macOS"), ["aac_encoder"]),
                                                   "--enable-features")  # fmt: skip
    assert "PlatformAudioEncoder" in features_flag(emulation.chromium_flags(env("Android"), ["aac_encoder"]),
                                                   "--enable-features")  # fmt: skip
    assert not emulation.aac_encoder(env("macOS"))  # a build without 0097: no encoder, nothing claimed
    assert not emulation.aac_encoder(env("Linux"), ["aac_encoder"])
    monkeypatch.setattr(emulation.sys, "platform", "darwin")
    flags = emulation.chromium_flags(env("Linux"))
    assert "PlatformAudioEncoder" in features_flag(flags, "--disable-features")
    assert "PlatformAudioEncoder" not in features_flag(emulation.chromium_flags(env("macOS")), "--enable-features")
    # no identity (desktop-linux, "the browser as it is on this host"): this host's own OS, a Mac's AAC stays on
    assert emulation.aac_encoder(BrowserEnvironmentConfig())
    assert "PlatformAudioEncoder" not in features_flag(emulation.chromium_flags(BrowserEnvironmentConfig()), "--disable-features")
    monkeypatch.setattr(emulation.sys, "platform", "linux")
    assert not emulation.aac_encoder(BrowserEnvironmentConfig(), ["aac_encoder"])  # a Linux host's own: none


def test_the_android_microphones_channels_and_echo_canceller():
    """Patch 0098: the Pixel 9a's microphone lists echoCancellation "all" and channelCount up to 2; a session's
    microphone takes both from the capture, the switch passes the platform's echo canceller; an identity without a
    capture gets its OS's (macOS, Android)."""
    from lds.devicelab.sessions import microphone_format
    from lds.media.audio import audio_devices_switch
    from lds.runtime.browser import emulation

    pixel = {"capabilities": {"channelCount": {"max": 2, "min": 1}, "echoCancellation": [True, False, "all"]}}
    assert microphone_format(pixel) == {"channels": 2, "echo_canceller": True}
    windows = {"capabilities": {"channelCount": {"max": 1, "min": 1}, "echoCancellation": [True, False, "remote-only"]}}
    assert microphone_format(windows) == {"channels": 1, "echo_canceller": False}
    assert microphone_format(None) == {} and microphone_format({"capabilities": {"channelCount": 2}}) == {}
    doc = json.loads(base64.b64decode(audio_devices_switch([("Default", "/m.wav")], [], 48000, 2,
                                                            default_named=False, echo_canceller=True)[20:]))  # fmt: skip
    assert doc["echo_canceller"] is True and doc["channels"] == 2
    assert "echo_canceller" not in json.loads(base64.b64decode(
        audio_devices_switch([], [], 48000, 1, default_named=False)[20:]))  # fmt: skip
    android = BrowserEnvironmentConfig(client_hints={"platform": "Android"})
    assert emulation.echo_canceller(android) and not emulation.echo_canceller(android, False)
    assert not emulation.echo_canceller(BrowserEnvironmentConfig(client_hints={"platform": "Windows"}))


def test_the_file_camera_switch_carries_each_cameras_photo_state():
    from lds.media.cameras.manager import file_cameras_switch

    photos = camera_photos(PIXEL_MODES, PIXEL_DEFAULT)
    switch = file_cameras_switch("/f.mjpeg", FRONT, "user", [(BACK, "environment", [[640, 480, 30]], photos[BACK])],
                                 [[640, 480, 30]], photos[FRONT])  # fmt: skip
    cams = json.loads(base64.b64decode(switch.split("=", 1)[1]))
    assert cams[0]["photo"] == photos[FRONT] and cams[1]["photo"] == photos[BACK]
    old = json.loads(base64.b64decode(file_cameras_switch("/f.mjpeg", FRONT, "user", [(BACK, None, None)])[19:]))
    assert all("photo" not in c for c in old)  # a build without 0096 refuses the key


def test_ffmpeg_is_found_off_path(tmp_path, monkeypatch):
    """A Mac's launchd PATH has no /opt/homebrew/bin and an Android session failed with ffmpeg_missing: LDS_FFMPEG,
    the package managers' directories and the media extra's static ffmpeg are looked at too."""
    import lds.media as media

    exe = tmp_path / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")  # Windows finds only PATHEXT's names
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    same = lambda found: found is not None and os.path.normcase(found) == os.path.normcase(exe)  # noqa: E731 -- .EXE
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(media, "_FFMPEG_DIRS", ())
    monkeypatch.setenv("LDS_FFMPEG", str(exe))
    assert same(media.ffmpeg_tool())
    monkeypatch.setenv("LDS_FFMPEG", str(tmp_path))
    assert same(media.ffmpeg_tool()) and media.ffmpeg_tool("ffprobe") is None
    monkeypatch.delenv("LDS_FFMPEG")
    monkeypatch.setattr(media, "_FFMPEG_DIRS", (str(tmp_path),))
    assert same(media.ffmpeg_tool())


async def test_an_android_session_on_windows_fetches_androids_open_fonts(monkeypatch):
    """Windows and macOS have none of the files Android's fonts.xml names: an Android device's session fetches the
    open `android` set (open_fonts, SHA-256 pinned) first; a Mac device's session or a Linux host fetches nothing."""
    from lds.devicelab import open_fonts, sessions

    fetched = []

    class Fonts:
        async def hashes(self):
            return {}

    class Lab:
        fonts = Fonts()

    class Ctx:
        def __init__(self, platform, fonts=None):
            env = {"client_hints": {"platform": platform}, **({"fonts": fonts} if fonts else {})}
            self.params = {"browser": {"environment": env}}

        async def progress(self, *_a):
            pass

    async def fetch(library, sets, *_a):
        fetched.append(sets)
        return {}

    monkeypatch.setattr(open_fonts, "fetch", fetch)
    s = sessions.Sessions(None, Lab())
    replanned = []

    async def replan(ctx):  # the plan made before the fetch takes the fetched files (with_fonts)
        replanned.append(ctx)

    lacks_3d = False

    async def lacks(_ctx):
        return lacks_3d

    monkeypatch.setattr(s, "_replan_fonts", replan)
    monkeypatch.setattr(s, "_lacks_emoji_3d", lacks)
    monkeypatch.setattr(sessions.sys, "platform", "win32")
    await s._android_fonts(Ctx("Android"))
    await s._android_fonts(Ctx("macOS"))
    assert fetched == [["android"]]
    # a Device Lab session has the fonts.xml set: a pin the library lacks (the COLRv1 emoji) is fetched; another
    # closed set is the profile's own
    await s._android_fonts(Ctx("Android", {"families": ["sans-serif"], "android": 16}))
    await s._android_fonts(Ctx("Android", {"families": ["Roboto"]}))
    assert fetched == [["android"], ["android"]] and len(replanned) == 2
    # Noto 3D Emoji (218 MiB) only for a capture that measured it; the session goes on when it cannot be had
    fetched.clear(), replanned.clear()
    lacks_3d = True
    await s._android_fonts(Ctx("Android"))
    assert fetched == [["android"], ["emoji-3d"]] and len(replanned) == 2

    async def offline(library, sets, *_a):
        if sets == ["emoji-3d"]:
            raise LdsError("font_download", "HTTP 403")
        return await fetch(library, sets)

    monkeypatch.setattr(open_fonts, "fetch", offline)
    await s._android_fonts(Ctx("Android"))
    assert len(replanned) == 3
    fetched.clear()
    monkeypatch.setattr(sessions.sys, "platform", "linux")
    await s._android_fonts(Ctx("Android"))
    assert fetched == []


def test_a_session_planned_before_the_fetch_takes_its_font_rows_again():
    """A first Pixel session on a fresh Windows host: planned with no Android file in the library,
    fonts.families was UNSUPPORTED and not compared; after the fetch the font rows and set are the new plan's."""
    from types import SimpleNamespace

    from lds.devicelab.schemas import ExpectedRow
    from lds.devicelab.sessions import with_fonts
    from lds.schemas.environment import FontSet

    old = {"env": {"timezone": "Europe/Prague"}, "rows": [
        {"parameter": "fonts.families", "plan": "UNSUPPORTED"}, {"parameter": "browser.timezone", "plan": "INFO"}]}
    row = ExpectedRow(adapter="fonts", parameter="fonts.families", source=["Roboto"], requested=["sans-serif"],
                      plan="APPLY")  # fmt: skip
    r = SimpleNamespace(rows=[row], env=SimpleNamespace(fonts=FontSet(families=["sans-serif"], android=17)))
    new = with_fonts(old, r)
    assert [x["parameter"] for x in new["rows"]] == ["browser.timezone", "fonts.families"]
    assert new["rows"][1]["plan"] == "APPLY" and new["env"]["fonts"]["android"] == 17
    assert new["env"]["timezone"] == "Europe/Prague" and old["rows"][0]["plan"] == "UNSUPPORTED"


def test_file_cameras_carry_the_device_cameras_facing_on_a_build_without_0046():
    """Round 12 (Windows host, Pixel 9a session): the phone's back camera was missing on a build without 0046
    (camera_facing: V4L2, Linux only), as its status dropped env.camera_facing and with it the other file cameras.
    A file camera (0065) with 0067's modes carries the facing and lists the device's other cameras itself."""
    from lds.services.consistency import Context, _param_status

    env = BrowserEnvironmentConfig(camera_facing={"camera 1, facing front": "user", "camera 0, facing back": "environment"})
    windows = {"file_cameras", "camera_formats"}  # Windows' and macOS' builds: no 0046
    ctx = Context(runtime="chromium", isolation="process", build_version="158.0.0.0", build_patch={"features": windows})
    assert _param_status(env, ctx)["camera_facing"] != "UNSUPPORTED"
    ctx = Context(runtime="chromium", isolation="process", build_version="158.0.0.0", build_patch={"features": []})
    assert _param_status(env, ctx)["camera_facing"] == "UNSUPPORTED"


def test_a_mac_sessions_camera_rows_name_the_camera_in_the_sessions_language():
    """Round 12 (Windows host, MacBook behind a German exit): the session names the camera as a German Mac
    does ("MacBook Air-Kamera"), the capture had it in Russian ("Камера MacBook Air"): camera_modes and camera_photo
    were MISMATCH on the label alone. The report asks for the label the session's language gives."""
    from lds.devicelab.report import session_labels
    from lds.services import apple_names

    ru = "Камера MacBook Air (0000:0001)"
    row = ExpectedRow(adapter="browser", parameter="capabilities.camera_modes", requested={ru: [[640, 480, 30.0]]},
                      plan="APPLY")  # fmt: skip
    de = BrowserEnvironmentConfig(platform="MacIntel", locale="de-DE", languages=["de-DE", "de"])
    want = apple_names.device_name(ru, "de-DE", "macos")
    assert want != ru and session_labels(row, de).requested == {want: [[640, 480, 30.0]]}
    assert session_labels(row, de.model_copy(update={"locale": "ru"})).requested == {ru: [[640, 480, 30.0]]}
    windows = BrowserEnvironmentConfig(platform="Win32", locale="de-DE")
    assert session_labels(row, windows) is row  # only a Mac identity's names are localized
