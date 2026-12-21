"""GrapheneOS's Vanadium: the surfaces its patches change from Chrome on Android, each
reproduced through Chromium's own prefs, features and content settings, and an upright phone's cameras."""

import base64
import json
import re

from lds.devicelab.resolve import camera_modes, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc
from lds.media.cameras.manager import file_cameras_switch, phone_camera_rotation
from lds.runtime.browser import emulation
from lds.runtime.browser.android_fonts import RELEASES, release_for
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.unit.test_devicelab_resolve import FIXTURES, STOCK, host, profile, rows


def vanadium() -> DeviceSnapshotDoc:
    """The Android fixture with the Vanadium capture's observations laid over it."""
    d = json.loads((FIXTURES / "android_chrome.json").read_text())
    over = json.loads((FIXTURES / "android_vanadium_surfaces.json").read_text())["observations"]
    key = {(o["category"], o["name"]): o for o in over}
    d["observations"] = [key.pop((o["category"], o["name"]), o) for o in d["observations"]] + list(key.values())
    return DeviceSnapshotDoc.model_validate(d)


def test_vanadiums_defaults_are_the_sessions():
    r = resolve(profile(), {"s1": vanadium()}, host(features=[*STOCK, "webrtc_mdns_host", "webrtc_mdns_direct", "sensors", "ch_brand"]))
    env, by = r.env, rows(r)
    assert env is not None
    # 0108: no UDP but through a proxy, so no candidate at all without STUN
    assert env.webrtc_policy == "disable_non_proxied_udp"
    assert by["network.webrtc_ice"].requested == {"types": [], "protocols": [], "host": [], "raddr_hidden": True}
    # 0083, 0086 and the user's location: blocked for every site; the sensors deny as the device's did
    assert {"accelerometer", "gyroscope", "magnetometer", "background-sync", "geolocation"} <= set(
        env.blocked_permissions or []
    )
    assert "camera" not in (env.blocked_permissions or [])
    assert by["capabilities.permissions"].plan == "APPLY"
    assert by["capabilities.permissions"].requested["background-sync"] == "denied"
    assert set(by["capabilities.sensors"].requested["generic"].values()) == {"NotAllowedError", "unsupported"}
    assert env.sensors is not None and env.sensors.types == []
    # 0131 Do Not Track, 0134 one language in navigator.languages beside a full Accept-Language
    assert env.do_not_track is True and by["browser.do_not_track"].requested is True
    assert env.reduce_accept_language is True and "ReduceAcceptLanguage" in by["browser.languages"].reason
    flags = emulation.chromium_flags(env, frozenset())
    assert any(f.startswith("--enable-features=") and "ReduceAcceptLanguage" in f for f in flags)
    assert emulation.permission_overrides(env, {"geolocation": "granted"})["geolocation"] == "granted"  # its own
    assert emulation.permission_overrides(env, {})["background-sync"] == "denied"
    # 0135, 0167: Chrome's brand with the reduced User-Agent's hints, no variations of Google's
    assert env.client_hints is not None and env.client_hints.model == "K"
    assert emulation.reduced_hints(env) and not emulation.google_chrome(env)
    assert "Vanadium" in by["network.client_data"].reason


def test_a_reduced_platform_version_is_no_android_release():
    """Vanadium reports Android 10.0.0 and model K (0167): its fonts.xml is the newest release's, not Android 13's."""
    assert release_for("10.0.0", "K") == RELEASES[-1]
    assert release_for("10.0.0", "Pixel 9a") == RELEASES[0] and release_for("15.0.0") == 15


def test_an_upright_phones_cameras_have_their_landscape_modes():
    """Upright, a phone's frames come turned (the default open 480x640): its modes are the sensor's, as in the
    landscape capture of the same Pixel; the ladder, read from the format, is not turned."""
    obs = {(o.category, o.name): o.value for o in vanadium().observations}
    modes = camera_modes(obs["capabilities", "camera_modes"], "android", obs["capabilities", "camera_default"])
    front = modes["camera 1, facing front"]["modes"]
    assert front[0] == [640, 480, 30.0] and [1280, 720, 60.0] in front
    assert modes["camera 0, facing back"]["modes"][0] == [640, 480, 30.0]
    plain = resolve(profile(), {"s1": vanadium()}, host(features=[*STOCK, "camera_formats"]))
    assert rows(plain)["capabilities.camera_default"].plan == "UNSUPPORTED"  # no 0110: frames unturned
    turned = resolve(profile(), {"s1": vanadium()}, host(features=[*STOCK, "camera_formats", "camera_rotation"]))
    assert rows(turned)["capabilities.camera_default"].requested == {"width": 480, "height": 640, "frameRate": 30}
    old = json.loads((FIXTURES / "android_chrome.json").read_text())
    over = {(o["category"], o["name"]): o for o in json.loads((FIXTURES / "android_vanadium_surfaces.json").read_text())
            ["observations"]}  # fmt: skip
    old["observations"] = [over.pop((o["category"], o["name"]), o) for o in old["observations"]] + list(over.values())
    for o in old["observations"]:
        if (o["category"], o["name"]) == ("browser", "version"):
            o["value"] = "149.0.7827.5"
        if (o["category"], o["name"]) == ("platform", "user_agent"):
            o["value"] = re.sub(r"Chrome/[\d.]+", "Chrome/149.0.0.0", o["value"])
    planned = resolve(profile(), {"s1": DeviceSnapshotDoc.model_validate(old)},
                      host(features=[*STOCK, "camera_formats", "camera_rotation"]))  # fmt: skip
    cam = rows(planned)["capabilities.camera_default"]
    assert cam.plan == "UNSUPPORTED" and "Chrome 149" in cam.reason
    assert rows(turned)["capabilities.camera_default"].plan == "APPLY"


def test_chrome_on_android_turns_a_phones_frames_to_its_screen():
    """VideoCaptureCamera.getCameraRotation: front 270 and back 90 upright, none in landscape (patch 0110)."""
    assert [phone_camera_rotation(f, 0) for f in ("user", "environment")] == [270, 90]
    assert [phone_camera_rotation(f, 90) for f in ("user", "environment")] == [0, 0]
    switch = file_cameras_switch("/c.mjpeg", "camera 1, facing front", "user",
                                 [("camera 0, facing back", "environment", None, None)], display=0)  # fmt: skip
    cams = json.loads(base64.b64decode(switch.split("=", 1)[1]))
    assert [c.get("rotation") for c in cams] == [270, 90]
    landscape = file_cameras_switch("/c.mjpeg", "camera 1, facing front", "user", display=90)
    assert "rotation" not in json.loads(base64.b64decode(landscape.split("=", 1)[1]))[0]


def test_the_pdf_viewer_is_the_devices():
    """Chrome 157 on Android 17 has its PDF viewer (pdfViewerEnabled, five plugins), Vanadium turns it off
    (0121); an Android identity without a capture keeps Chrome on Android's none."""
    r = resolve(profile(), {"s1": vanadium()}, host(features=[*STOCK, "ch_brand"]))
    assert r.env is not None and r.env.pdf_viewer is False and rows(r)["browser.pdf_viewer"].requested is False
    android = {"client_hints": {"platform": "Android", "mobile": True}}

    def external(**kw):
        env = BrowserEnvironmentConfig.model_validate({**android, **kw})
        return emulation.profile_prefs(env, "allow")["plugins"]["always_open_pdf_externally"]

    assert (external(), external(pdf_viewer=True), external(pdf_viewer=False)) == (True, False, True)


def test_navigator_extras_compare_without_chromes_version():
    """appVersion carries the running build's Chrome version, as the User-Agent: a 157 capture against a 158 session
    differs by it alone, which is no difference LDS should report."""
    from lds.devicelab.resolve import COMPARED_VIEW

    view = COMPARED_VIEW["browser.navigator_extras"]
    ua = "5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{}.0.0.0 Mobile Safari/537.36"
    assert view({"app_version": ua.format(157), "plugins": []}) == view({"app_version": ua.format(158), "plugins": []})
    assert view(None) is None
