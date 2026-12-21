"""The device camera's controls from its capture: Safari's (zoom, focus distance, white balance, torch,
background blur, power efficiency) for a WebKit session's camera (native/webkit 0079), Chrome's ImageCapture state for
a Chromium file camera (0096), a capture before page 6 read from its run's media part, and the verify rows. The
cameras are an iPhone 18 Pro Max's and a MacBook Air's in Safari and a Pixel 9a's."""

import base64
import json

from lds.devicelab import engines, report
from lds.devicelab.portability import capture_run_snapshot
from lds.devicelab.resolve import (
    HostInfo,
    camera_controls,
    camera_photos,
    chromium_photo,
    resolve,
    webkit_photo,
)
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.runtime import webkit
from lds.services.consistency import PATCHED
from tests.unit.test_camera_photo_aac import BACK, FIXTURES, FRONT, PIXEL_DEFAULT, PIXEL_MODES

FRONT_IOS, BACK_IOS, MAC_SAFARI = "Front Camera", "Back Camera", "MacBook Air Camera"
IPHONE = {
    "main": {"label": FRONT_IOS, "ladder": [],
             "settings": {"aspectRatio": 0.5625, "backgroundBlur": False, "facingMode": "user", "frameRate": 30,
                          "height": 1280, "powerEfficient": False, "whiteBalanceMode": "continuous", "width": 720,
                          "zoom": 1},
             "capabilities": {"aspectRatio": {"max": 4032, "min": 0.000248015873015873}, "backgroundBlur": [False],
                              "facingMode": ["user"], "focusDistance": {"min": 0.2},
                              "frameRate": {"max": 60, "min": 1}, "height": {"max": 4032, "min": 1},
                              "powerEfficient": [False], "whiteBalanceMode": ["manual", "continuous"],
                              "width": {"max": 4032, "min": 1}, "zoom": {"max": 10, "min": 1}}},
    "cameras": [{"label": FRONT_IOS, "same_as_main": True}, {
        "label": BACK_IOS,
        "settings": {"backgroundBlur": False, "facingMode": "environment", "frameRate": 30, "height": 480,
                     "powerEfficient": False, "torch": False, "whiteBalanceMode": "continuous", "width": 640,
                     "zoom": 1},
        "capabilities": {"backgroundBlur": [False], "facingMode": ["environment"], "focusDistance": {"min": 0.02},
                         "frameRate": {"max": 60, "min": 1}, "height": {"max": 3024, "min": 1},
                         "powerEfficient": [False, True], "torch": True, "whiteBalanceMode": ["manual", "continuous"],
                         "width": {"max": 4032, "min": 1}, "zoom": {"max": 10, "min": 0.5}}}]}  # fmt: skip
MAC = {"main": {"label": MAC_SAFARI, "ladder": [],
                "settings": {"aspectRatio": 1.7777777777777777, "backgroundBlur": False, "frameRate": 30,
                             "height": 720, "width": 1280},
                "capabilities": {"aspectRatio": {"max": 1920, "min": 0.0005208333333333333}, "backgroundBlur": [False],
                                 "frameRate": {"max": 30, "min": 1}, "height": {"max": 1920, "min": 1},
                                 "width": {"max": 1920, "min": 1}}},
       "cameras": [{"label": MAC_SAFARI, "same_as_main": True}]}  # fmt: skip


def test_safaris_controls_are_the_webkit_cameras_and_chromes_the_file_cameras():
    """An iPhone's camera: Safari's controls as captured (the back camera's zoom from 0.5, a focus distance with no
    upper bound, power efficiency [false, true]) for WebKit; for a Chromium camera only ImageCapture's fields with
    both bounds (0096 refuses the rest). A Mac's lists no facing mode and no power efficiency."""
    photos = camera_photos(IPHONE)
    back = photos[BACK_IOS]
    assert back["capabilities"]["focusDistance"] == {"min": 0.02} and back["capabilities"]["zoom"]["min"] == 0.5
    assert webkit_photo(back) == {
        "capabilities": {"whiteBalanceMode": ["manual", "continuous"], "focusDistance": {"min": 0.02},
                         "zoom": {"min": 0.5, "max": 10}, "torch": True, "backgroundBlur": [False],
                         "powerEfficient": [False, True]},
        "settings": {"whiteBalanceMode": "continuous", "zoom": 1, "torch": False, "backgroundBlur": False,
                     "powerEfficient": False}}  # fmt: skip
    assert chromium_photo(back) == {
        "capabilities": {"whiteBalanceMode": ["manual", "continuous"], "zoom": {"min": 0.5, "max": 10}, "torch": True},
        "settings": {"whiteBalanceMode": "continuous", "zoom": 1, "torch": False}}  # fmt: skip
    controls = camera_controls(IPHONE)
    assert controls[FRONT_IOS] == {
        "capabilities": {"whiteBalanceMode": ["manual", "continuous"], "focusDistance": {"min": 0.2},
                         "zoom": {"min": 1, "max": 10}, "backgroundBlur": [False], "powerEfficient": [False],
                         "facingMode": ["user"]},
        "settings": {"whiteBalanceMode": "continuous", "zoom": 1}}  # fmt: skip
    assert controls[BACK_IOS]["settings"] == {"whiteBalanceMode": "continuous", "zoom": 1, "torch": False}
    assert camera_controls(MAC) == {MAC_SAFARI: {"capabilities": {"backgroundBlur": [False]}}}
    assert chromium_photo(camera_photos(MAC)[MAC_SAFARI]) is None
    # a Pixel's on WebKit: no step (WebKit keeps none), its zoom of both bounds; on Chromium as before (0096)
    pixel = camera_controls(PIXEL_MODES, PIXEL_DEFAULT)
    assert pixel[FRONT]["capabilities"]["zoom"] == {"min": 1, "max": 10}
    assert chromium_photo(camera_photos(PIXEL_MODES, PIXEL_DEFAULT)[BACK]) == camera_photos(PIXEL_MODES,
                                                                                           PIXEL_DEFAULT)[BACK]  # fmt: skip


def test_a_capture_before_page_6_gives_its_cameras_from_the_runs_media_part():
    """Every inbox run before collector 1.12 (the A37's, the iPhones') kept its cameras in the media part only."""
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    cam = {**IPHONE["main"], "capabilities": {**IPHONE["main"]["capabilities"], "deviceId": "x", "groupId": "y"}}
    run = {"snapshot": doc, "media": {"camera": cam, "cameras": IPHONE["cameras"]}}
    obs = {o["name"]: o for o in capture_run_snapshot(run)["observations"]}
    value = obs["camera_modes"]["value"]
    assert value["main"]["capabilities"] == IPHONE["main"]["capabilities"] and value["cameras"] == IPHONE["cameras"]
    snap = DeviceSnapshotDoc.model_validate(capture_run_snapshot(run))
    assert camera_controls(snap.value("capabilities", "camera_modes")) == camera_controls(IPHONE)
    doc["observations"].append({"category": "capabilities", "name": "camera_modes", "status": "available",
                                "method": "measurement", "source": "", "value": MAC, "note": ""})  # fmt: skip
    kept = capture_run_snapshot({"snapshot": doc, "media": {"camera": cam}})
    assert [o["value"] for o in kept["observations"] if o["name"] == "camera_modes"] == [MAC]  # the page's own


def test_a_run_listed_before_the_grant_takes_the_media_parts_device_names():
    """Every capture run lists its devices before the camera grant (no labels) and again in its media part after
    it; a WebKit session of an iPhone 18 Pro Max run got Safari's two stock cameras, so none of the six
    cameras' controls (keyed by name) applied and capabilities.camera_photo was a MISMATCH."""
    from lds.devicelab.engines import captured_devices

    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    doc["observations"] = [o for o in doc["observations"] if o["name"] != "media_devices"] + [
        {"category": "capabilities", "name": "media_devices", "status": "available", "method": "api", "source": "",
         "value": [{"kind": "audioinput", "label": "", "facing": None}, {"kind": "videoinput", "label": "",
                                                                         "facing": None}], "note": ""}]  # fmt: skip
    devices = [{"kind": "audioinput", "label": "Mikrofon iPhonu"}, {"kind": "videoinput", "label": FRONT_IOS},
               {"kind": "videoinput", "label": BACK_IOS}, {"kind": "audiooutput", "label": "Reproduktor"}]  # fmt: skip
    snap = DeviceSnapshotDoc.model_validate(capture_run_snapshot({"snapshot": doc, "media": {"devices": devices}}))
    assert [d["label"] for d in captured_devices(snap, "videoinput")] == [FRONT_IOS, BACK_IOS]
    assert snap.value("capabilities", "media_devices")[0] == {"kind": "audioinput", "label": "Mikrofon iPhonu",
                                                               "facing": None}  # fmt: skip
    named = capture_run_snapshot({"snapshot": doc, "media": {"devices": [{"kind": "videoinput", "label": ""}]}})
    assert named == doc  # nothing named after the grant either: the page's list stays


def test_a_run_that_listed_no_devices_gives_a_safari_session_the_devices_cameras():
    """A collector 1.0 run (an iPhone 17e, MacBooks' Safari runs) has no media_devices in its
    snapshot, only in its media part; the WebKit session got Safari's stock cameras without the device's modes and
    controls (WebKit's mock modes: camera_modes, camera_answers and camera_photo MISMATCH). A new import takes the
    media part's list; a snapshot imported before names its cameras by its modes."""
    doc = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    doc["observations"] = [o for o in doc["observations"] if o["name"] not in ("media_devices", "camera_modes")]
    devices = [{"kind": "audioinput", "label": "MacBook Air Microphone"}, {"kind": "videoinput", "label": MAC_SAFARI}]
    run = {"snapshot": doc, "media": {"camera": MAC["main"], "cameras": MAC["cameras"], "devices": devices}}
    new = DeviceSnapshotDoc.model_validate(capture_run_snapshot(run))
    assert [d["label"] for d in engines.captured_devices(new, "videoinput")] == [MAC_SAFARI]
    old = DeviceSnapshotDoc.model_validate(capture_run_snapshot({**run, "media": {"camera": MAC["main"]}}))
    assert old.value("capabilities", "media_devices") is None
    for snap, mic in ((new, "MacBook Air Microphone"), (old, "Built-in Microphone")):  # the old one: Safari's usual
        device = engines.webkit_device({"s1": snap})
        assert device["capture_devices"][:2] == [("camera", MAC_SAFARI, ""), ("microphone", mic, "")]
        assert device["camera_modes"][0]["modes"] and device["camera_controls"][0]


def test_a_webkit_camera_gets_its_controls_and_the_row_is_judged_by_the_sessions_capture():
    """0079: LDS_CAPTURE_LIST's "controls" only for a prefix that has them; the camera_photo row is PATCHED there,
    UNSUPPORTED without, and the session's capture page decides APPLIED or MISMATCH."""
    device = {"capture_devices": [("camera", FRONT_IOS, "user", "/c/f.mjpeg"), ("camera", BACK_IOS, "environment")],
              "camera_controls": [camera_controls(IPHONE)[FRONT_IOS], camera_controls(IPHONE)[BACK_IOS]]}  # fmt: skip
    listed = json.loads(base64.b64decode(webkit.device_env(device, {"capture_files", "camera_controls"})
                                         ["LDS_CAPTURE_LIST"]))  # fmt: skip
    assert listed[1]["controls"]["capabilities"]["zoom"] == {"min": 0.5, "max": 10}
    old = json.loads(base64.b64decode(webkit.device_env(device, {"capture_files"})["LDS_CAPTURE_LIST"]))
    assert all("controls" not in c for c in old)  # a library without 0079 refuses the key
    want = {k: webkit_photo(s) for k, s in camera_photos(IPHONE).items()}
    row = ExpectedRow(adapter="browser", parameter="capabilities.camera_photo", source=camera_photos(IPHONE),
                      requested=want, plan="APPLY", reason="r")  # fmt: skip
    assert engines.applies(row.parameter, "camera_photo", want, frozenset({"camera_controls"})) == PATCHED
    assert engines.applies(row.parameter, "camera_photo", want, frozenset()) is None
    assert engines.wants_capture([row])
    doc = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    doc["observations"].append({"category": "capabilities", "name": "camera_modes", "status": "available",
                                "method": "measurement", "source": "", "value": IPHONE, "note": ""})  # fmt: skip
    seen = DeviceSnapshotDoc.model_validate(doc)
    feats = frozenset({"camera_controls"})
    assert engines._captured_row(row, seen, feats).result == "APPLIED"
    # a camera the device listed but did not measure (8 listed, 6 measured on an iPhone 18 Pro Max) is not compared
    extra = {**IPHONE, "cameras": [*IPHONE["cameras"], {"label": "Telephoto", "settings": {"zoom": 1},
                                                        "capabilities": {"zoom": {"min": 1, "max": 1}}}]}  # fmt: skip
    doc["observations"][-1]["value"] = extra
    assert engines._captured_row(row, DeviceSnapshotDoc.model_validate(doc), feats).result == "APPLIED"
    doc["observations"][-1]["value"] = MAC
    assert engines._captured_row(row, DeviceSnapshotDoc.model_validate(doc), feats).result == "MISMATCH"
    assert engines._captured_row(row, "no camera granted", feats).result == "INFO"
    assert engines._captured_row(row, seen, frozenset()).result == "UNSUPPORTED"


def test_the_row_compares_no_photo_part_the_device_did_not_capture():
    """A capture before page 7 has no photo capabilities: the session's (Chromium's track sizes) are not compared."""
    want = {BACK: chromium_photo({**camera_photos(PIXEL_MODES, PIXEL_DEFAULT)[BACK], "photo": {}})}
    row = ExpectedRow(adapter="browser", parameter="capabilities.camera_photo", requested=want, plan="APPLY")
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    doc["observations"] += [{"category": "capabilities", "name": n, "status": "available", "method": "api",
                             "source": "", "value": v, "note": ""}
                            for n, v in (("camera_modes", PIXEL_MODES), ("camera_default", PIXEL_DEFAULT))]  # fmt: skip
    assert report.observed(DeviceSnapshotDoc.model_validate(doc), row)[BACK] == want[BACK]


def test_the_resolver_plans_each_engines_controls():
    """Chromium sessions of a Chrome capture get 0096's state (env.camera_photo); a WebKit session of a Safari capture
    Safari's controls as its row, PATCHED with 0079 and UNSUPPORTED without it."""
    feats = ["user_agent", "client_hints", "camera_formats", "camera_photo"]
    build = {"id": "b1", "version": "158.0.8127.88", "major": 158, "features": feats}
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    doc["observations"] = [o for o in doc["observations"] if o["name"] not in ("camera_modes", "camera_default")]
    doc["observations"] += [{"category": "capabilities", "name": n, "status": "available", "method": "api",
                             "source": "", "value": v, "note": ""}
                            for n, v in (("camera_modes", PIXEL_MODES), ("camera_default", PIXEL_DEFAULT))]  # fmt: skip
    chromium = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": DeviceSnapshotDoc.model_validate(doc)},
                       HostInfo("linux", build, True, {"Arial"}, None))  # fmt: skip
    rows = {r.parameter: r for r in chromium.rows}
    assert chromium.env is not None and chromium.env.camera_photo == camera_photos(PIXEL_MODES, PIXEL_DEFAULT)
    assert rows["capabilities.camera_photo"].requested == chromium.env.camera_photo
    safari = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    safari["observations"].append({"category": "capabilities", "name": "camera_modes", "status": "available",
                                   "method": "measurement", "source": "", "value": IPHONE, "note": ""})  # fmt: skip
    snap = DeviceSnapshotDoc.model_validate(safari)
    for features, plan, how in ((frozenset({"camera_controls"}), "APPLY", PATCHED),
                                (frozenset(), "UNSUPPORTED", "UNSUPPORTED")):  # fmt: skip
        wk = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": snap},
                     HostInfo("linux", build, True, {"Arial"}, None, webkit=True, webkit_features=features))  # fmt: skip
        row = next(r for r in wk.rows if r.parameter == "capabilities.camera_photo")
        assert row.requested[BACK_IOS]["capabilities"]["powerEfficient"] == [False, True]
        assert (row.plan, row.mechanism) == (plan, how), row
    # the cameras' modes and each request's answer: WebKit 0062's, judged from the session's capture as on Chromium
    # (a WebKit session of an iPhone run had neither row)
    for features, plan, how in ((frozenset({"camera_modes"}), "APPLY", PATCHED),
                                (frozenset(), "UNSUPPORTED", "UNSUPPORTED")):  # fmt: skip
        wk = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": snap},
                     HostInfo("linux", build, True, {"Arial"}, None, webkit=True, webkit_features=features))  # fmt: skip
        rows = {r.parameter: r for r in wk.rows}
        assert rows["capabilities.camera_answers"].requested["main"] == [720, 1280, 30, None]
        assert {(rows[p].plan, rows[p].mechanism) for p in ("capabilities.camera_modes",
                                                            "capabilities.camera_answers")} == {(plan, how)}
        assert {"capabilities.camera_modes", "capabilities.camera_answers"} <= engines.CAPTURED_ROWS.keys()


def test_the_webkit_capture_run_answers_the_profiles_permissions(monkeypatch):
    """The camera row is judged from the session's capture page, which reads the cameras only where the profile grants
    them: run_capture passes the profile's permission states to the runner, as the probe run does."""
    import pytest

    from lds.core.errors import LdsError

    seen = []
    monkeypatch.setattr(webkit, "run", lambda env, url, **kw: seen.append(kw))
    with pytest.raises(LdsError, match="no valid document"):  # the fake run posted nothing
        engines.run_capture({}, {}, (), permissions={"camera": "granted"})  # type: ignore[arg-type]
    assert seen[0]["permissions"] == {"camera": "granted"}


def test_each_request_of_the_first_camera_is_a_native_or_scaled_answer_to_compare():
    """capabilities.camera_answers (round 12, the Mac agent's Pixel 9a session): every request of the capture page as
    [width, height, frameRate, resizeMode]; a session whose first open is native where the device scaled (Chromium's
    selection takes the native 1280x720@60 at 30 fps) is a MISMATCH the row names, not hidden in the mode list."""
    from lds.devicelab.resolve import camera_answers

    answers = camera_answers(PIXEL_MODES, PIXEL_DEFAULT)
    assert answers == {"main": [1280, 720, 30, "crop-and-scale"],
                       "ladder": [[640, 480, 60, "crop-and-scale"], [1280, 720, 60, "none"], [1920, 1080, 60, "none"],
                                  [1920, 1080, 60, "none"], [3840, 2160, 30, "none"]],
                       "default": [640, 480, 30, "none"]}  # fmt: skip
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    doc["observations"] = [o for o in doc["observations"] if o["name"] not in ("camera_modes", "camera_default")]
    doc["observations"] += [{"category": "capabilities", "name": n, "status": "available", "method": "api",
                             "source": "", "value": v, "note": ""}
                            for n, v in (("camera_modes", PIXEL_MODES), ("camera_default", PIXEL_DEFAULT))]  # fmt: skip
    feats = ["user_agent", "client_hints", "camera_formats", "camera_photo"]
    build = {"id": "b1", "version": "158.0.8127.88", "major": 158, "features": feats}
    snap = DeviceSnapshotDoc.model_validate(doc)
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": snap},
                HostInfo("linux", build, True, {"Arial"}, None))  # fmt: skip
    row = ExpectedRow.model_validate(next(x for x in r.rows if x.parameter == "capabilities.camera_answers").model_dump())
    assert row.requested == answers and report.observed(snap, row) == answers
    session = json.loads(json.dumps(doc))
    main = next(o for o in session["observations"] if o["name"] == "camera_modes")["value"]["main"]
    main["settings"]["resizeMode"] = "none"
    assert report.observed(DeviceSnapshotDoc.model_validate(session), row)["main"] == [1280, 720, 30, "none"]


def test_a_session_compares_no_default_open_the_devices_capture_has_not():
    """An iPhone 18 Pro Max run (collector 1.11, no page 7) in a WebKit session: the session's capture page opens
    the camera with getUserMedia({video: true}) too, whose 640x480@30 made both camera rows MISMATCH; a capture with
    a default open still has it compared."""
    from lds.devicelab.resolve import camera_answers, camera_modes

    doc = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    default = {"settings": {"width": 640, "height": 480, "frameRate": 30}}
    doc["observations"] += [{"category": "capabilities", "name": n, "status": "available", "method": "measurement",
                             "source": "", "value": v, "note": ""}
                            for n, v in (("camera_modes", IPHONE), ("camera_default", default))]  # fmt: skip
    session = DeviceSnapshotDoc.model_validate(doc)
    os_family = session.value("platform", "os_family")
    for parameter, want in (
        ("capabilities.camera_answers", camera_answers(IPHONE)),
        ("capabilities.camera_modes", {k: m["modes"] for k, m in camera_modes(IPHONE, os_family).items()}),
    ):
        row = ExpectedRow(adapter="browser", parameter=parameter, requested=want, plan="APPLY")
        assert report.observed(session, row) == want, parameter
    with_default = camera_answers(IPHONE, {"settings": {"width": 1280, "height": 720, "frameRate": 30}})
    row = ExpectedRow(adapter="browser", parameter="capabilities.camera_answers", requested=with_default, plan="APPLY")
    assert report.observed(session, row)["default"] == [640, 480, 30, None]  # compared: a difference to show


def test_contested_camera_ladder_plans_camera_answers_unsupported_while_keeping_modes():
    """When another active stream held the camera open during capture, Chromium locked applyConstraints() to the in-use
    format (either staying at 640x480 for 1280x720 requests or cropping 1280x720 to 640x480 despite native 640x480@30).
    Those answers are impossible for an uncontested camera, so camera_answers is planned UNSUPPORTED while camera_modes
    and camera_default still apply; an uncontested ladder stays APPLY."""
    from lds.devicelab.resolve import camera_ladder_contested

    def make_cam(ladder: list[tuple[str, int, int, int, str]]) -> tuple[dict, dict]:
        modes = {
            "main": {
                "label": "HD User Facing (0408:403d)",
                "settings": {"width": 1280, "height": 720, "frameRate": 30, "resizeMode": "none"},
                "capabilities": {"width": {"min": 1, "max": 1280}, "height": {"min": 1, "max": 720},
                                 "frameRate": {"min": 0, "max": 30}},
                "ladder": [
                    {"requested": req, "settings": {"width": w, "height": h, "frameRate": fps, "resizeMode": rm}}
                    for req, w, h, fps, rm in ladder
                ],
            },
            "cameras": [{"label": "HD User Facing (0408:403d)", "same_as_main": True}],
        }
        default = {
            "label": "HD User Facing (0408:403d)",
            "same_as_main": True,
            "settings": {"width": 640, "height": 480, "frameRate": 30, "resizeMode": "none"},
            "capabilities": modes["main"]["capabilities"],
        }
        return modes, default

    normal = make_cam([
        ("640x480@60", 640, 480, 30, "none"), ("1280x720@60", 1280, 720, 30, "none"),
        ("1920x1080@60", 1280, 720, 30, "none"), ("2560x1440@60", 1280, 720, 30, "none"),
        ("3840x2160@60", 1280, 720, 30, "none"),
    ])
    locked_low = make_cam([
        ("640x480@60", 640, 480, 30, "none"), ("1280x720@60", 640, 480, 30, "none"),
        ("1920x1080@60", 640, 480, 30, "none"), ("2560x1440@60", 640, 480, 30, "none"),
        ("3840x2160@60", 640, 480, 30, "none"),
    ])
    locked_high = make_cam([
        ("640x480@60", 640, 480, 30, "crop-and-scale"), ("1280x720@60", 1280, 720, 30, "none"),
        ("1920x1080@60", 1280, 720, 30, "none"), ("2560x1440@60", 1280, 720, 30, "none"),
        ("3840x2160@60", 1280, 720, 30, "none"),
    ])
    assert camera_ladder_contested(normal[0], "windows", normal[1]) is None
    assert camera_ladder_contested(PIXEL_MODES, "android", PIXEL_DEFAULT) is None
    assert "1280x720@60" in (camera_ladder_contested(locked_low[0], "windows", locked_low[1]) or "")
    assert "640x480@60" in (camera_ladder_contested(locked_high[0], "windows", locked_high[1]) or "")

    feats = ["user_agent", "client_hints", "camera_formats"]
    build = {"id": "b1", "version": "159.0.8154.112", "major": 159, "features": feats}
    host = HostInfo("linux", build, True, {"Arial"}, None)
    for (modes, default), expect_plan in ((normal, "APPLY"), (locked_low, "UNSUPPORTED"), (locked_high, "UNSUPPORTED")):
        doc = json.loads((FIXTURES / "windows_chrome_nvidia.json").read_text())
        doc["observations"] = [o for o in doc["observations"] if o["name"] not in ("camera_modes", "camera_default")]
        doc["observations"] += [
            {"category": "capabilities", "name": n, "status": "available", "method": "measurement", "source": "",
             "value": v, "note": ""}
            for n, v in (("camera_modes", modes), ("camera_default", default))
        ]
        r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"),
                    {"s1": DeviceSnapshotDoc.model_validate(doc)}, host)
        by_param = {row.parameter: row for row in r.rows}
        assert by_param["capabilities.camera_modes"].plan == "APPLY"
        assert by_param["capabilities.camera_default"].plan == "APPLY"
        assert by_param["capabilities.camera_answers"].plan == expect_plan
        if expect_plan == "UNSUPPORTED":
            assert "in-use format" in by_param["capabilities.camera_answers"].reason
