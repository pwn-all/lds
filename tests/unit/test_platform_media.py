"""A device's codecs, media answers, EME, display, system colors and platform UI without a browser (patch
0049): the launch switches by class and from a capture, what the resolver plans from a collector 1.5.0 capture
(and from an older one), the validator's mechanisms and accuracy, and the report's comparisons."""

import base64
import json

import pytest
from pydantic import ValidationError

from lds.devicelab.report import UNOBSERVED_DEEP, _same, build_report, observed
from lds.devicelab.resolve import EDITING_PROBE, codec_of, predicted_media_caps
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import NATIVE, PATCHED, UNSUPPORTED, Context, validate
from tests.unit.test_device_surfaces import ALL, ANDROID, WINDOWS, env, fixture, plan

MEDIA = frozenset({"codecs_deny", "media_caps", "display_color", "system_colors", "wheel", "barcode_formats", "webxr",
                   "physical_memory", "icu_android", "frame_rate", "window_chrome"})  # fmt: skip
MAC = {"user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/157.0.0.0 Safari/537.36", "client_hints": {"platform": "macOS"}}  # fmt: skip


def switches(e: BrowserEnvironmentConfig, features=ALL) -> dict[str, str]:
    flags = emulation.native_flags(e, frozenset(features))
    return {f[2:].partition("=")[0]: f.partition("=")[2] for f in flags}


def b64(value: str):
    return json.loads(base64.b64decode(value))


def test_a_phone_gets_its_class_display_media_xr_heap_and_android_icu_data():
    s = switches(env(**ANDROID, device_memory=8, max_fps=60))
    assert s["lds-display-color"] == "srgb,1"
    assert b64(s["lds-media-caps"]) == {k: [True, True, True] for k in ("h264", "hevc", "vp8", "vp9")}
    assert s["lds-barcode-formats"].split(",") == emulation.ANDROID_BARCODES
    assert s["lds-xr"] == "immersive-ar" and s["lds-physical-memory"] == "8192" and s["lds-icu-data"] == "android"
    assert s["lds-frame-rate"] == "60" and "lds-max-fps" not in s  # exactly, not only lowering
    assert "lds-wheel" not in s and "lds-codecs-deny" not in s and "lds-system-colors" not in s
    flags = emulation.chromium_flags(env(**ANDROID))
    settings = next(f for f in flags if f.startswith("--blink-settings="))
    assert settings.endswith(
        ",editingBehaviorType=3,selectTrailingWhitespaceEnabled=false,forceAndroidOverlayScrollbar=true"
    )
    assert not any("OverlayScrollbar" in f for f in flags if f.startswith("--enable-features="))
    # without patch 0049 nothing of it is passed (the browser would refuse an unknown switch), --lds-max-fps stays
    old = switches(env(**ANDROID, device_memory=8, max_fps=60), ALL - MEDIA)
    assert not set(old) & {"lds-display-color", "lds-media-caps", "lds-barcode-formats", "lds-xr",
                           "lds-physical-memory", "lds-icu-data", "lds-frame-rate"}  # fmt: skip
    assert old["lds-max-fps"] == "60"


def test_desktops_get_their_platforms_editing_scrollbars_wheel_and_no_xr():
    w = switches(env(**WINDOWS))
    assert w["lds-display-color"] == "srgb,0" and w["lds-wheel"] == "100" and w["lds-xr"] == "none"
    assert "lds-barcode-formats" not in w and "lds-icu-data" not in w  # Chrome on Windows has no BarcodeDetector
    wf = emulation.chromium_flags(env(**WINDOWS, global_privacy_control=True))
    assert (
        "--blink-settings=editingBehaviorType=1,selectTrailingWhitespaceEnabled=true,showContextMenuOnMouseUp=true"
        in wf
    )
    assert (
        "--enable-features=GlobalPrivacyControlForce,SecurePaymentConfirmationBrowser" in wf
    )  # Windows: classic (Fluent) scrollbars
    m = switches(env(**MAC))
    assert m["lds-display-color"] == "p3,1" and m["lds-barcode-formats"].split(",") == emulation.MAC_BARCODES
    mf = emulation.chromium_flags(env(**MAC, global_privacy_control=True))
    assert [f for f in mf if "features=" in f] == [
        "--enable-features=GlobalPrivacyControlForce,OverlayScrollbar:mode/overlay,SecurePaymentConfirmationBrowser"
    ]
    assert (
        "--blink-settings=editingBehaviorType=0,selectTrailingWhitespaceEnabled=false,smartInsertDeleteEnabled=true"
        in mf
    )
    assert not any("OverlayScrollbar" in f for f in emulation.chromium_flags(env(**MAC, scrollbars="classic")))
    linux = switches(env())  # this build's own: nothing of patch 0049 to pass
    assert not {k for k in linux if k in {"lds-display-color", "lds-xr", "lds-media-caps", "lds-wheel"}}
    assert not any("editingBehaviorType" in f for f in emulation.chromium_flags(env()))


def test_a_macs_wheel_is_macos_notch_model():
    """Patch 0052: a Mac profile gets --lds-wheel=mac (its notch a tenth of a line, accelerated as a model: plausible);
    a build without wheel_mac passes nothing (the wheel stays this host's: UNSUPPORTED); a profile's own pixels win.
    A Mac capture's 4.000244140625 is no whole notch: the plan keeps the model."""
    assert switches(env(**MAC))["lds-wheel"] == "mac"
    assert "lds-wheel" not in switches(env(**MAC), ALL - {"wheel_mac"})
    assert switches(env(**MAC, wheel_delta=40))["lds-wheel"] == "40"
    ctx = Context("chromium", "process", "157.0.8103.78", {"features": sorted(ALL)})
    mac = validate(env(**MAC), ctx)
    assert (mac.params["wheel_delta"], mac.accuracy["wheel_delta"]) == (PATCHED, "plausible")
    old = validate(
        env(**MAC), Context("chromium", "process", "157.0.8103.78", {"features": sorted(ALL - {"wheel_mac"})})
    )
    assert old.params["wheel_delta"] == UNSUPPORTED and "wheel_delta" not in old.accuracy
    assert validate(env(**WINDOWS), ctx).accuracy["wheel_delta"] == "class"  # Windows's 100
    doc = fixture("windows_chrome_nvidia")
    for o in doc["observations"]:
        if (o["category"], o["name"]) == ("capabilities", "wheel"):
            o["value"] = {"delta_mode": 0, "delta_y": 4.000244140625, "wheel_delta_y": 120}
    r, rows = plan(doc)
    assert r.env is not None and r.env.wheel_delta is None and rows["capabilities.wheel"].plan == "INFO"


def test_extended_desktop_icu_is_selected_only_for_edge_on_a_build_that_installs_it():
    doc = fixture("windows_chrome_nvidia")
    features = ALL | {"icu_edge"}
    for family in ("chrome", "opera", "edge"):
        for o in doc["observations"]:
            if (o["category"], o["name"]) == ("browser", "family"):
                o["value"] = family
            if (o["category"], o["name"]) == ("capabilities", "intl") and family == "edge":
                o["value"] = {"date_locales": ["chr", "kok", "qu"], "collator_locales": ["chr", "kok", "lo"]}
        current, rows = plan(doc, features)
        old, previous = plan(doc, ALL - {"icu_edge"})
        row = rows["capabilities.intl"]
        assert row.plan == "APPLY" and row.accuracy == "class"
        assert "lds-icu-data" not in switches(old.env)
        if family == "edge":
            assert row.mechanism == PATCHED and row.requested["date_locales"] == ["chr", "kok", "qu"]
            assert switches(current.env, features)["lds-icu-data"] == "edge"
            assert "lds-icu-data" not in switches(current.env, ALL - {"icu_edge"})
            assert previous["capabilities.intl"].plan == "UNSUPPORTED"
            assert "icu_edge" in previous["capabilities.intl"].reason
        else:
            assert previous["capabilities.intl"].plan == "APPLY"
            assert "lds-icu-data" not in switches(current.env, features)


def test_captured_values_reach_their_switches():
    colors = {"light": {"highlight": "b3d7ffff"}, "dark": {"highlight": "3f638bff"}}
    e = env(**WINDOWS, codecs_deny=["av1", "flac"], system_colors=colors, wheel_delta=120, xr_modes=["immersive-vr"],
            physical_memory=16384, media_caps={"h264": {"power_efficient": True, "hardware": True}},
            display_color={"gamut": "rec2020", "hdr": True})  # fmt: skip
    s = switches(e)
    # the captured colors over Chrome's Windows palette (the OS's colors, which no build takes from its host)
    want = {s: {**emulation.WINDOWS_SYSTEM_COLORS[s], **colors[s]} for s in ("light", "dark")}
    assert s["lds-codecs-deny"] == "av1,flac" and b64(s["lds-system-colors"]) == want and s["lds-wheel"] == "120"
    assert b64(switches(env(**WINDOWS))["lds-system-colors"]) == emulation.WINDOWS_SYSTEM_COLORS
    assert emulation.system_colors(env()) is None  # another platform without a capture: the build's own
    assert s["lds-xr"] == "immersive-vr" and s["lds-physical-memory"] == "16384"
    assert b64(s["lds-media-caps"]) == {"h264": [True, True, True]} and s["lds-display-color"] == "rec2020,1"


def test_the_schema_refuses_what_the_patch_refuses():
    for bad in ({"codecs_deny": ["HEVC"]}, {"codecs_deny": []}, {"codecs_deny": ["av1", "av1"]},
                {"system_colors": {"light": {"Highlight": "b3d7ffff"}}}, {"system_colors": {"dim": {}}},
                {"system_colors": {"light": {"highlight": "rgb(1,2,3)"}}}, {"barcode_formats": ["qr"]},
                {"xr_modes": ["inline"]}, {"physical_memory": 128}, {"wheel_delta": 0}, {"media_caps": {}},
                {"media_caps": {"H264": {"power_efficient": True, "hardware": True}}}):  # fmt: skip
        with pytest.raises(ValidationError):
            BrowserEnvironmentConfig.model_validate(bad)


def test_the_validator_states_the_mechanisms_and_honest_accuracy():
    def report(e: BrowserEnvironmentConfig, features=ALL):
        return validate(e, Context("chromium", "process", "157.0.8103.78", {"features": sorted(features)}))

    phone = report(env(**ANDROID, device_memory=8))
    for key, acc in (("display_color", "plausible"), ("media_caps", "plausible"), ("xr_modes", "plausible"),
                     ("physical_memory", "plausible"), ("icu_data", "class"), ("window_chrome", "class"),
                     ("editing", "bit_exact"), ("barcode_formats", "class")):  # fmt: skip
        assert phone.params[key] in (PATCHED, NATIVE) and phone.accuracy[key] == acc, key
    # without patch 0061 detect() finds no barcode: only getSupportedFormats() is the device's
    assert report(env(**ANDROID), ALL - {"barcode_decoder"}).accuracy["barcode_formats"] == "plausible"
    captured = report(env(**ANDROID, display_color={"gamut": "p3", "hdr": True}, codecs_deny=["av1"]))
    assert captured.accuracy["display_color"] == captured.accuracy["codecs_deny"] == "bit_exact"
    assert report(env(**ANDROID, device_memory=8), ALL - MEDIA).params["display_color"] == UNSUPPORTED
    # without patch 0051 a stream of a denied codec still plays: the answers alone are not the device's
    assert (
        report(env(**ANDROID, codecs_deny=["av1"]), ALL - {"codecs_deny_decode"}).accuracy["codecs_deny"] == "plausible"
    )
    assert report(env()).params["display_color"] == NATIVE  # Linux: this build's own


def test_codec_names_follow_chromium():
    assert [codec_of(t) for t in ('video/mp4; codecs="avc1.42E01E"', 'video/mp4; codecs="hvc1.1.6.L93.B0"',
                                  'video/webm; codecs="vp9"', 'video/mp4; codecs="vp09.00.10.08"',
                                  'audio/mp4; codecs="mp4a.40.2"', "audio/mpeg", 'audio/mp4; codecs="ac-3"',
                                  'audio/mp4; codecs="ec-3"', 'video/mp4; codecs="dvh1.05.06"')] == [
        "h264", "hevc", "vp9", "vp9", "aac", "mp3", "ac3", "eac3", "dolbyvision"]  # fmt: skip


def test_a_1_5_capture_plans_the_devices_own_values():
    r, rows = plan(fixture("android_chrome"), ALL - {"hevc_software"})  # a build without patch 0058
    e = r.env
    assert (
        e is not None and e.display_color is not None and (e.display_color.gamut, e.display_color.hdr) == ("p3", True)
    )
    assert e.codecs_deny is None  # the device has every codec this build has
    assert e.media_caps is not None and set(e.media_caps) == {"h264", "vp8", "vp9", "av1"}  # no HEVC decoder here
    assert e.media_caps["av1"].hardware is False and e.media_caps["h264"].hardware is True
    assert e.enable_widevine is None and e.system_colors is not None and e.xr_modes == ["immersive-ar"]
    assert e.icu_data == "android" and e.barcode_formats is not None and e.scrollbars is None  # a phone: overlay
    # V8's heap from the memory it was sized from, not deviceMemory's 8 GiB (a 1928 MiB heap corresponds to 7616 MiB)
    assert e.physical_memory == emulation.memory_for_heap(rows["capabilities.js_heap"].requested, True)
    assert emulation.memory_for_heap(2021654528, True) == 7616 and emulation.memory_for_heap(4294705152, False) == 8000
    for parameter, acc in (("display.color_gamut", "bit_exact"), ("display.dynamic_range", "bit_exact"),
                           ("capabilities.media_caps", "plausible"), ("capabilities.system_colors", "bit_exact"), ("capabilities.xr", "plausible"),
                           ("capabilities.barcode_formats", "class"), ("capabilities.js_heap", "plausible"),
                           ("capabilities.intl", "class"), ("capabilities.window_chrome", "class")):  # fmt: skip
        row = rows[parameter]
        assert (row.plan, row.mechanism, row.accuracy) == ("APPLY", PATCHED, acc), row
    assert rows["capabilities.media_caps"].requested["hevc"] == {
        "supported": False,
        "smooth": False,
        "power_efficient": False,
        "hardware": False,
    }
    # protected content blocked; the device had Widevine (its L1 too): an honest INFO row
    eme = rows["capabilities.eme"]
    assert (eme.plan, eme.requested["com.widevine.alpha"], eme.requested["org.w3.clearkey"]) == ("INFO", None, [""])
    assert eme.reason.startswith("protected content blocked by decision") and "HW_SECURE_ALL" in eme.reason
    assert "enable_widevine true" in eme.alternative
    linux = fixture("android_chrome")  # the same device as a Linux one: blocked all the same
    for o in linux["observations"]:
        if o["name"] == "os_family":
            o["value"] = "linux"
    lr, lrows = plan(linux, ALL - {"hevc_software"})
    assert lr.env is not None and lr.env.enable_widevine is None and lrows["capabilities.eme"].plan == "INFO"
    assert rows["capabilities.editing"].requested == EDITING_PROBE["android"]
    assert rows["capabilities.window_chrome"].requested == ["loadTimes", "csi"]
    assert "zxing-cpp" in rows["capabilities.barcode_formats"].reason  # patch 0061 decodes them
    # a browser on Android that is not Chrome: its pages have chrome.app, its detector knows no format (patch 0193)
    other = fixture("android_chrome")
    for o in other["observations"]:
        if (new := {"window_chrome": ["loadTimes", "csi", "app"], "barcode_formats": []}.get(o["name"])) is not None:
            o["value"] = new
    # and allows no page some features, whatever the page's own header says (patch 0199)
    surface = {"policy_denied": ["geolocation", "hid", "idle-detection", "keyboard-map", "payment", "unload"]}
    other["observations"].append({"category": "browser", "name": "engine_surface", "status": "available",
                                  "source": "document.featurePolicy", "method": "api", "value": surface})  # fmt: skip
    o_, orows = plan(other)
    assert o_.env.policy_denied == ["idle-detection", "keyboard-map"]
    assert o_.env.chrome_app is True and o_.env.barcode_formats == []
    assert orows["capabilities.window_chrome"].requested == ["loadTimes", "csi", "app"]
    assert orows["capabilities.barcode_formats"].requested == []
    flags = emulation.native_flags(o_.env, ALL)
    assert "--lds-chrome-app" in flags and "--lds-barcode-formats=none" in flags
    assert "--lds-policy-denied=idle-detection,keyboard-map" in flags
    o_, orows = plan(other, ALL - {"chrome_app", "barcode_none", "policy_denied"})  # an older build: Chrome's
    assert o_.env.policy_denied is None
    assert o_.env.chrome_app is None and orows["capabilities.window_chrome"].requested == ["loadTimes", "csi"]
    assert not {"--lds-chrome-app", "--lds-barcode-formats=none"} & set(emulation.native_flags(o_.env, ALL))
    _, old_rows = plan(fixture("android_chrome"), ALL - {"barcode_decoder"})
    barcodes = old_rows["capabilities.barcode_formats"]
    assert barcodes.accuracy == "plausible" and "finds no barcode" in barcodes.reason
    assert rows["capabilities.wheel"].plan == "INFO"
    # the storage quota: Chromium's own, compared; the permission states the device's (blocked where it denies them)
    assert rows["browser.storage_quota_mb"].plan == "INFO" and rows["browser.storage_quota_mb"].source is not None
    perms = rows["capabilities.permissions"]
    assert perms.plan == "APPLY" and set(perms.requested) <= set(perms.source) and "camera" not in perms.requested
    # a build without patch 0049: UNSUPPORTED rows, and their values leave the env
    r2, rows2 = plan(fixture("android_chrome"), ALL - MEDIA)
    assert rows2["display.color_gamut"].plan == rows2["capabilities.media_caps"].plan == "UNSUPPORTED"
    assert r2.env is not None and r2.env.display_color is None and r2.env.media_caps is None


def test_codecs_the_device_lacks_are_denied_and_hevc_stays_unsupported():
    doc = fixture("android_chrome")
    for o in doc["observations"]:
        if (o["category"], o["name"]) == ("capabilities", "video_codecs"):
            o["value"] = {'video/mp4; codecs="av01.0.05M.08"': False, 'video/mp4; codecs="hvc1.1.6.L93.B0"': True,
                          'video/mp4; codecs="avc1.42E01E"': True}  # fmt: skip
    r58, rows58 = plan(doc)  # patch 0058: this build decodes HEVC, the device's answer is requested
    assert rows58["capabilities.video_codecs"].requested['video/mp4; codecs="hvc1.1.6.L93.B0"'] is True
    assert "capabilities.video_codecs.missing_on_host" not in rows58 and r58.env.codecs_deny == ["av1"]
    assert "--lds-hevc-decoder=software" in emulation.native_flags(r58.env, ALL)
    r, rows = plan(doc, ALL - {"hevc_software"})
    assert r.env is not None and r.env.codecs_deny == ["av1"]
    row = rows["capabilities.video_codecs"]
    assert (row.plan, row.mechanism, row.accuracy) == ("APPLY", PATCHED, "bit_exact")
    assert row.requested == {'video/mp4; codecs="av01.0.05M.08"': False, 'video/mp4; codecs="hvc1.1.6.L93.B0"': False,
                             'video/mp4; codecs="avc1.42E01E"': True}  # fmt: skip
    missing = rows["capabilities.video_codecs.missing_on_host"]
    assert missing.plan == "UNSUPPORTED" and "HEVC" in missing.reason


def older(name: str) -> dict:
    """The fixture as a collector 1.4.0 capture had it: without the 1.5.0 values."""
    doc = fixture(name)
    new = {"media_caps", "eme", "system_colors", "scrollbar", "editing", "window_chrome", "barcode_formats", "xr",
           "js_heap", "intl", "permissions", "wheel"}  # fmt: skip
    doc["observations"] = [o for o in doc["observations"] if o["category"] != "capabilities" or o["name"] not in new]
    return doc


def test_an_older_capture_plans_the_class_and_says_so():
    _r, rows = plan(older("windows_chrome_nvidia"))
    assert rows["capabilities.media_caps"].accuracy == "plausible" and "1.5.0" in rows["capabilities.media_caps"].reason
    assert rows["capabilities.xr"].requested == {"inline": True, "immersive-vr": False, "immersive-ar": False}
    assert rows["capabilities.scrollbar"].requested == 15 and rows["capabilities.scrollbar"].accuracy == "class"
    assert rows["capabilities.editing"].requested == EDITING_PROBE["win"]
    assert rows["capabilities.system_colors"].plan == "NOT_REQUESTED"
    assert rows["capabilities.eme"].plan == "APPLY"  # protected content blocked whatever the capture
    _r, mac = plan(older("macos_safari_m1"))  # Safari: a WebKit session plans none of Chromium's rows
    assert "capabilities.media_caps" not in mac


def session(**values) -> DeviceSnapshotDoc:
    doc = fixture("android_chrome")
    for o in doc["observations"]:
        if o["category"] == "capabilities" and o["name"] in values:
            o["value"] = values[o["name"]]
    return DeviceSnapshotDoc.model_validate(doc)


def test_the_report_compares_what_a_page_can_tell():
    e, d = env(**ANDROID), session()

    def same(parameter, requested, doc=d):
        r = ExpectedRow(adapter="browser", parameter=parameter, requested=requested, plan="APPLY")
        return _same(r, observed(doc, r), doc, e, "", None)

    caps = {"h264": {"smooth": True, "power_efficient": True, "hardware": True}}
    want = predicted_media_caps(("h264", "hevc", "vp8", "vp9", "av1"), caps, set())
    assert want["vp8"] == {"supported": True, "smooth": True, "power_efficient": False, "hardware": False}
    assert not same("capabilities.media_caps", want)  # the fixture's VP8 is hardware decoded
    heap = d.value("capabilities", "js_heap")
    assert same("capabilities.js_heap", heap * 1.05) and not same("capabilities.js_heap", heap * 1.2)  # bucketed
    formats = d.value("capabilities", "barcode_formats")
    assert same("capabilities.barcode_formats", formats) and not same("capabilities.barcode_formats", formats[::-1])


def test_hevc_is_decoded_by_this_builds_ffmpeg_for_a_device_whose_chrome_has_it():
    """Patch 0058: --lds-hevc-decoder=software for a Mac, Windows, Android or ChromeOS identity or a
    capture with HEVC in media_caps, never for a device that lacks HEVC (codecs_deny) or a Linux identity, and only
    with a build whose FFmpeg has the decoder (hevc_software)."""
    on = "lds-hevc-decoder"
    for identity in (MAC, WINDOWS, ANDROID):
        assert switches(env(**identity))[on] == "software"
        assert on not in switches(env(**identity, codecs_deny=["hevc"]))
        assert on not in switches(env(**identity), ALL - {"hevc_software"})
    assert on not in switches(env())  # this Linux build's own HEVC: a hardware decoder, or none
    hw = {"smooth": True, "power_efficient": True, "hardware": True}
    assert switches(env(media_caps={"hevc": hw}))[on] == "software"  # a Linux capture with a hardware decoder
    deny: set[str] = set()
    assert predicted_media_caps(["hevc"], {}, deny)["hevc"]["supported"] is False  # a build without 0058
    from lds.devicelab.resolve import build_codecs

    soft = predicted_media_caps(["hevc"], {}, deny, build_codecs({"hevc_software"}))["hevc"]
    assert soft == {"supported": True, "smooth": True, "power_efficient": False, "hardware": False}


def test_a_first_party_storage_access_prompt_is_unsupported():
    """Chromium grants storage-access on a first-party page; a capture's prompt is not applied."""
    from lds.devicelab.resolve import STORAGE_ACCESS_FIRST_PARTY

    doc = fixture("android_chrome")
    for o in doc["observations"]:
        if (o["category"], o["name"]) == ("capabilities", "permissions"):
            o["value"] = {**o["value"], "storage-access": "prompt"}
    r, rows = plan(doc)
    row = rows["capabilities.permissions"]
    assert row.plan == "APPLY" and "storage-access" not in row.requested
    prompt = rows["capabilities.permissions.storage_access"]
    assert (prompt.plan, prompt.source, prompt.reason) == ("UNSUPPORTED", "prompt", STORAGE_ACCESS_FIRST_PARTY)
    assert r.env is not None and "storage-access" not in (r.env.blocked_permissions or [])


def test_media_containers_enables_audio_3gpp_for_identities_that_support_it():
    """Patch 0134 (--lds-media-containers=audio/3gpp): a Chromium-based browser that answers canPlayType('audio/3gpp')
    (e.g. Edge on Windows) gets the switch on builds with media_containers, plans UNSUPPORTED on builds without it
    (never passing an unknown switch), and leaves Chrome captures without audio/3gpp unchanged."""
    from lds.devicelab.resolve import media_containers_of

    with pytest.raises(ValidationError):
        env(media_containers=[])
    with pytest.raises(ValidationError):
        env(media_containers=["audio/3gpp", "audio/3gpp"])
    with pytest.raises(ValidationError):
        env(media_containers=["video/3gpp"])

    e = env(**WINDOWS, media_containers=["audio/3gpp"])
    assert switches(e)["lds-media-containers"] == "audio/3gpp"
    assert "lds-media-containers" not in switches(e, ALL - {"media_containers"})

    def c(feats):
        return Context("chromium", "process", "159.0.8154.112", build_patch={"features": sorted(feats)})

    assert validate(e, c(ALL)).params["media_containers"] == PATCHED
    assert validate(e, c(ALL - {"media_containers"})).params["media_containers"] == UNSUPPORTED

    edge_mime = {
        "hash": "243faca5408e3fb5",
        "kept": ["audio/mpeg", "audio/3gpp", "video/3gpp"],
        "answers": {
            "audio/mpeg": {
                "audioSupport": "probably",
                "videoSupport": "probably",
                "mediaSourceSupport": True,
                "mediaRecorderSupport": False,
            },
            "audio/3gpp": {
                "audioSupport": "maybe",
                "videoSupport": "maybe",
                "mediaSourceSupport": False,
                "mediaRecorderSupport": False,
            },
            "video/3gpp": {
                "audioSupport": "maybe",
                "videoSupport": "maybe",
                "mediaSourceSupport": False,
                "mediaRecorderSupport": False,
            },
        },
    }
    chrome_mime = {
        "hash": "c9955faf2f6aa901",
        "kept": ["audio/mpeg", "video/3gpp"],
        "answers": {
            **edge_mime["answers"],
            "audio/3gpp": {
                "audioSupport": "",
                "videoSupport": "",
                "mediaSourceSupport": False,
                "mediaRecorderSupport": False,
            },
        },
    }
    assert media_containers_of(edge_mime) == ["audio/3gpp"]
    assert media_containers_of(chrome_mime) == []

    doc = fixture("windows_chrome_nvidia")
    doc["observations"] = [o for o in doc["observations"] if o["name"] != "media_type_answers"] + [
        {
            "category": "capabilities",
            "name": "media_type_answers",
            "status": "available",
            "method": "api",
            "source": "",
            "value": edge_mime,
            "note": "",
        }
    ]
    r_with, rows_with = plan(doc, ALL)
    assert r_with.env is not None and r_with.env.media_containers == ["audio/3gpp"]
    assert rows_with["capabilities.media_type_answers"].plan == "APPLY"
    assert rows_with["capabilities.media_type_answers"].mechanism == PATCHED

    r_old, rows_old = plan(doc, ALL - {"media_containers"})
    assert r_old.env is not None and r_old.env.media_containers is None
    assert rows_old["capabilities.media_type_answers"].plan == "UNSUPPORTED"
    assert "media_containers" in rows_old["capabilities.media_type_answers"].reason

    doc_chrome = fixture("windows_chrome_nvidia")
    doc_chrome["observations"] = [o for o in doc_chrome["observations"] if o["name"] != "media_type_answers"] + [
        {
            "category": "capabilities",
            "name": "media_type_answers",
            "status": "available",
            "method": "api",
            "source": "",
            "value": chrome_mime,
            "note": "",
        }
    ]
    r_ch, rows_ch = plan(doc_chrome, ALL - {"media_containers"})
    assert r_ch.env is not None and r_ch.env.media_containers is None
    assert rows_ch["capabilities.media_type_answers"].plan == "APPLY"


@pytest.mark.parametrize("platform", ["macOS", "Android", "Windows"])
def test_chrome_159_release_features_share_the_launch_switches(platform):
    ua = MAC["user_agent"].replace("157.", "159.") + (" Edg/159.0" if platform == "Windows" else "")
    e = env(user_agent=ua, client_hints={"platform": platform}, disable_background_networking=True,
            api_features={"FencedFrames": False})  # fmt: skip
    flags = emulation.chromium_flags(e)
    off = [f.split("=")[1].split(",") for f in flags if f.startswith("--disable-features=")]
    on = [f.split("=")[1].split(",") for f in flags if f.startswith("--enable-features=")]
    assert len(off) == len(on) == 1
    assert set(emulation.FENCED_FRAMES_DEPRECATION) <= set(off[0])
    assert "FencedFrames" in off[0] and "NetworkTimeServiceQuerying" in off[0]
    assert "SecurePaymentConfirmationBrowser" in on[0]
    # a field trial, not a version: a Chrome 159 whose window has them, or that no capture describes, keeps them
    for own in ({"FencedFrames": True}, None):
        kept = env(user_agent=ua, client_hints={"platform": platform}, api_features=own)
        assert not any("FencedFrames" in f for f in emulation.chromium_flags(kept)), own


def test_measured_media_grid_is_sparse_and_keeps_the_older_codec_fallback():
    from lds.devicelab.resolve import media_grid

    value = {
        "sizes": ["7680x4320x60", "1280x720x30", "3840x2160x60", "3840x2160x120"],
        "decode": {"h264": "sS sSe se s", "h264_10": "sS sS x -", "vp9": "sSe", "bad": "s s s s"},
        "encode_record": {"av1_high": "s - x sS"},
        "encode_webrtc": {"hevc": "sSe sSe x x"},
        "hw_decode": {"vp9_2": "011x"},
        "hw_encode": {"h264": "0111", "hevc": "xxxx"},
        "not_reached": ["vp8"],
    }
    expected = {
        "decode/h264": "ExxxesxS",
        "decode/h264_10": "Sxxxx-xS",
        "encode_record/av1_high": "-xxxxSxs",
        "encode_webrtc/hevc": "ExxxxxxE",
        "hw_decode/vp9_2": "1xxx1xx0",
        "hw_encode/h264": "1xxx11x0",
    }
    assert media_grid(value) == expected
    assert not media_grid(None) and not media_grid({"sizes": [[]]})
    assert not media_grid(dict(value, sizes=["1280x720x30"] * 4))
    doc = fixture("windows_chrome_nvidia")
    doc["observations"].append(
        {
            "category": "capabilities",
            "name": "media_grid",
            "status": "available",
            "method": "api",
            "source": "",
            "value": value,
            "note": "",
        }
    )
    current, _ = plan(doc, ALL)
    old, _ = plan(doc, ALL - {"media_grid"})
    assert current.env.media_grid == expected and old.env.media_grid is None
    assert current.env.media_caps == old.env.media_caps
    assert b64(switches(current.env)["lds-media-grid"]) == expected
    info = {"features": ["media_grid"]}
    assert emulation.platform_flags(current.env, info) == ["--enable-blink-features=MediaCapabilitiesEncodingInfo"]
    assert emulation.platform_flags(old.env, info) == []
    assert not media_grid({"sizes": ["1280x720x30"], "encode_record": {"vp8": "x"}})
    assert "lds-media-grid" not in switches(current.env, ALL - {"media_grid"})
    for invalid in ({"hw_encode/h264": "SSSSSSSS"}, {"decode/h264": "01"}, {"other": "xxxxxxxx"}):
        with pytest.raises(ValidationError):
            env(media_grid=invalid)


def test_a_hardware_encoder_writes_the_devices_own_configurations():
    from lds.devicelab.resolve import hardware_video

    baseline, high = "0142001effe10010" + "67" * 16, "0164001effe10011" + "67" * 16
    value = {
        "avc1.42001f prefer-hardware": {"description": baseline},
        "avc1.42001f prefer-software": {"description": "0142c01e"},
        "avc1.640028 prefer-hardware": {"description": high},
        "vp8 prefer-hardware": None,
    }
    assert hardware_video(value) == [baseline, high]
    for lacking in (None, {}, dict(value, **{"avc1.640028 prefer-hardware": None}), dict(value, **{"avc1.42001f prefer-hardware": {"description": "x"}})):
        assert hardware_video(lacking) is None

    grid = {"media_grid": {"hw_encode/h264": "11111xxx"}}
    flag = "lds-hardware-video"
    assert switches(env(**MAC, **grid))[flag] == "mac"
    assert switches(env(**MAC, **grid, hardware_video=[baseline, high]))[flag] == f"mac:{baseline},{high}"
    assert flag not in switches(env(**MAC, **grid), ALL - {"hardware_video"})
    assert flag not in switches(env(**MAC, media_grid={"hw_encode/h264": "00000xxx", "hw_decode/h264": "11111xxx"}))
    with pytest.raises(ValidationError):
        env(hardware_video=[baseline])
    phone = env(client_hints={"platform": "Android"})
    copies = "disable-gpu-memory-buffer-video-frames"  # of decoded frames, for the compositor
    assert copies in switches(phone) and copies not in switches(phone, ALL - {"hardware_video"})
    assert copies not in switches(env(**MAC))


def test_wasm_nan_is_an_architecture_fallback_for_the_device_class():
    doc = fixture("windows_chrome_nvidia")
    doc["observations"] = [o for o in doc["observations"] if o["name"] != "nan_sign"]
    doc["observations"].append(
        {
            "category": "cpu",
            "name": "instruction_set",
            "status": "available",
            "method": "api",
            "source": "",
            "value": {"nan": ["7fc00000"] * 4},
            "note": "",
        }
    )
    current, _ = plan(doc)
    assert current.env.default_nan == "arm"
    doc["observations"].append(
        {
            "category": "cpu",
            "name": "nan_sign",
            "status": "available",
            "method": "api",
            "source": "",
            "value": 255,
            "note": "",
        }
    )
    explicit, _ = plan(doc)
    assert explicit.env.default_nan == "x86"


def test_android_runtime_features_and_destination_resampling():
    desktop = {"InstallElement", "WebAppInstallation", "WebSpeechTimestamps", "WebAudioBypassOutputBuffering"}
    table = {"Android": [], "Linux": sorted(desktop), "Mac": sorted(desktop)}
    e = env(**ANDROID)
    assert emulation.blink_features(e, table, frozenset()) == ([], sorted(desktop | {"EyeDropperAPI"}))
    assert emulation.blink_features(env(**MAC), table, frozenset()) == ([], [])
    off = next(s for s in emulation.chromium_flags(e) if s.startswith("--disable-features="))
    android = {"InstallElement", "WebAppInstallation", "WebAudioRemoveAudioDestinationResampler"}
    assert android <= set(off.partition("=")[2].split(","))
    assert not any(f in s for s in emulation.chromium_flags(env(**MAC)) for f in android)


@pytest.mark.parametrize(
    ("platform", "renderer", "want"),
    [
        (MAC, "ANGLE (Apple, ANGLE Metal Renderer: Apple M4)", 16),
        (ANDROID, "ANGLE (ARM, Mali-G715, OpenGL ES 3.2)", 16),
        (ANDROID, "NVIDIA Tegra", 16),
        (ANDROID, "Adreno (TM) 740", 256),
        (WINDOWS, "Intel", 256),
    ],
)
def test_webgl_alignment_defaults_and_independent_webgpu_limit(platform, renderer, want):
    e = env(
        **platform,
        webgl="swiftshader",
        webgl_identity={"mode": "device", "unmasked_renderer": renderer},
        webgpu="gpu",
        webgpu_caps={"limits": {"minUniformBufferOffsetAlignment": 256}},
    )
    assert emulation.uniform_alignment(e) == want
    assert ("ubo16" in switches(e).get("lds-swiftshader", "")) == (want == 16)
    assert "ubo16" not in switches(e, ALL - {"swiftshader_ubo"}).get("lds-swiftshader", "")
    assert b64(switches(e)["lds-webgpu-caps"])["limits"] == {"minUniformBufferOffsetAlignment": 256}


@pytest.mark.parametrize("alignment", [16, 32, 64, 128, 256, 17, "16"])
def test_captured_uniform_alignment_overrides_the_gpu_class(alignment):
    from tests.unit.test_swiftshader_class import with_obs
    from tests.unit.test_webgl_device_caps import host, no_gpu, pixel
    from tests.unit.test_webgl_device_caps import plan as gpu_plan

    key = "UNIFORM_BUFFER_OFFSET_ALIGNMENT"
    doc = with_obs(pixel(), **{"gpu:extra_parameters": {key: alignment, "RED_BITS": 8}})
    r, rows = gpu_plan(doc, host(no_gpu(), ALL))
    if alignment in (17, "16"):
        assert "gpu.extra_parameters" not in rows
        return
    assert r.env.webgl_render.uniform_alignment == alignment
    row = rows["gpu.extra_parameters"]
    assert row.requested == {key: alignment} and row.plan == "APPLY"
    assert _same(row, observed(doc, row), doc, r.env, "", None)
    e = r.env.model_copy(update={"webgl": "swiftshader"})
    mode = switches(e).get("lds-swiftshader", "")
    assert (f"ubo{alignment}" in mode) == (alignment != 256)


def test_packed_color_storage_follows_each_captured_format():
    from tests.unit.test_swiftshader_class import with_obs
    from tests.unit.test_webgl_device_caps import host, no_gpu, pixel
    from tests.unit.test_webgl_device_caps import plan as gpu_plan

    formats = {"RGBA4": [6408, 5121], "RGB565": [6407, 33635], "RGB5_A1": [6408, 32820], "RGBA16F": False}
    doc = with_obs(pixel(), **{"gpu:extra_parameters": {"renderable": formats}})
    r, rows = gpu_plan(doc, host(no_gpu(), ALL))
    row = rows["gpu.extra_parameters"]
    assert _same(row, observed(doc, row), doc, r.env, "", None)
    # a session's own page does not read it: information, never another value
    for seen, result in ((doc, "APPLIED"), (pixel(), "INFO")):
        rep = {x["parameter"]: x for x in build_report([row], seen, r.env, "", None, None)["rows"]}
        assert rep["gpu.extra_parameters"]["result"] == result
    assert rep["gpu.extra_parameters"]["reason"].endswith(UNOBSERVED_DEEP)
    e = r.env.model_copy(update={"webgl": "swiftshader"})
    modes = switches(e)["lds-swiftshader"].split(",")
    assert [m for m in modes if m.startswith("rgba8_")] == ["rgba8_4444"]
    assert "rgba8_" not in switches(e, ALL - {"packed_targets"}).get("lds-swiftshader", "")


@pytest.mark.parametrize(
    ("renderer", "fallbacks"),
    [
        ("Apple, ANGLE Metal Renderer: Apple", []),
        ("Intel Inc., ANGLE Metal Renderer: Intel", ["rgba8_565", "rgba8_4444", "rgba8_5551"]),
        ("AMD, Radeon Direct3D11 vs_5_0 ps_5_0", ["rgba8_565"]),
        ("NVIDIA, GeForce Direct3D11 vs_5_0 ps_5_0", []),
    ],
)
def test_packed_color_storage_without_a_capture(renderer, fallbacks):
    e = env(webgl="swiftshader", webgl_identity={"mode": "device", "unmasked_renderer": f"ANGLE ({renderer})"})
    modes = switches(e).get("lds-swiftshader", "").split(",")
    assert [m for m in modes if m.startswith("rgba8_")] == fallbacks


@pytest.mark.parametrize(
    ("memory", "heap", "semi"),
    [
        (1024, 262, 2),
        (2048, 524, 4),
        (4096, 1048, 8),
        (6144, 1560, 8),
        (7328, 1856, 8),
        (7601, 1924.25, 8),
        (8192, 2144, None),
    ],
)
def test_android_heap_and_stack_share_one_v8_switch(memory, heap, semi):
    assert emulation.memory_for_heap(heap * 2**20, True) == memory
    for platform in (ANDROID, MAC, WINDOWS):
        e = env(**platform, physical_memory=memory, js_stack_kb=984)
        flags = emulation.chromium_flags(e, ALL)
        (js,) = [f.removeprefix("--js-flags=").split() for f in flags if f.startswith("--js-flags=")]
        assert "--stack-size=984" in js
        assert [f for f in js if f.startswith("--max-semi-space-size=")] == (
            [f"--max-semi-space-size={semi}"] if platform == ANDROID and semi else []
        )


@pytest.mark.parametrize("platform", ["macOS", "Windows", "Android", "Linux"])
@pytest.mark.parametrize("ua", [None, "Mozilla/5.0 Chrome/158.0.0.0"])
def test_platform_features_follow_the_profile_without_a_version_match(platform, ua):
    e = env(client_hints={"platform": platform}, user_agent=ua)
    flags = emulation.chromium_flags(e, ALL)
    enabled = {
        name for flag in flags if flag.startswith("--enable-features=") for name in flag.partition("=")[2].split(",")
    }
    disabled = {
        name for flag in flags if flag.startswith("--disable-features=") for name in flag.partition("=")[2].split(",")
    }
    assert ("SecurePaymentConfirmationBrowser" in enabled) == (platform != "Linux")
    assert ("SerialPortConnected" in disabled) == (platform == "Android")
    assert ("ApproximateGeolocationPermission" in enabled) == (platform == "Android")
    assert ("AdditionalDelayMainJob:AdditionalDelay/100ms" in enabled) == (platform == "Android")
    assert not any("DeviceBoundSession" in name or "SoftwareKeys" in name for name in enabled)
    assert "WebRtcHideLocalIpsWithMdns" not in disabled
