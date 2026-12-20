"""Values a real Chrome reports (per version and OS), keep_active, and what the diagnostics call unrealistic."""

import base64
import json
import wave

import pytest
from pydantic import ValidationError

from lds.diagnostics.service import analyze, realism
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.chrome_ranges import NAVIGATOR_PLATFORMS, grease_brand, ranges
from lds.services.consistency import Context, validate, wav_issue

WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
ANDROID_UA = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile "
              "Safari/537.36")
WEBVIEW_UA = ANDROID_UA.replace("K)", "K; wv)")
IOS_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"


def env(**kw):
    return BrowserEnvironmentConfig.model_validate(kw)


def issues(e, version="157.0.8103.78", **ctx):
    r = validate(e, Context(runtime="chromium", isolation="process", build_version=version, host="linux", **ctx))
    return {i["code"]: i["level"] for i in r.issues}


def test_device_memory_follows_the_chrome_version_and_os():
    desktop = env(user_agent=WIN_UA, device_memory=16)
    assert "device_memory_impossible" not in issues(desktop)  # Chrome 147+: 2..32 on desktop
    assert issues(desktop, "141.0.7390.37")["device_memory_impossible"] == "error"  # before 147: up to 8
    assert issues(env(user_agent=WIN_UA, device_memory=0.5))["device_memory_impossible"] == "error"
    assert "device_memory_impossible" not in issues(env(user_agent=WIN_UA, device_memory=0.5), "141.0.7390.37")
    phone = env(user_agent=ANDROID_UA, mobile=True, device_memory=16)
    assert issues(phone)["device_memory_impossible"] == "error"  # Android: 1..8
    assert "device_memory_impossible" not in issues(env(user_agent=ANDROID_UA, mobile=True, device_memory=1))
    assert issues(env(user_agent=IOS_UA, mobile=True, device_memory=4))["device_memory_impossible"] == "error"
    assert ranges(env(user_agent=ANDROID_UA), 157, "linux")["device_memory"] == [1, 2, 4, 8]
    with pytest.raises(ValidationError):
        env(device_memory=94)


def test_color_depth_platform_and_client_hints_are_what_chrome_sends():
    with pytest.raises(ValidationError):
        env(color_depth=32)  # only 24 or 30 (HDR)
    assert env(color_depth=30).color_depth == 30
    assert issues(env(user_agent=WIN_UA, platform="MacIntel"))["platform_impossible"] == "error"
    assert issues(env(platform="Linux aarch64"))["platform_impossible"] == "error"  # reduced: always x86_64
    assert "platform_impossible" not in issues(env(user_agent=ANDROID_UA, mobile=True, platform="Linux armv81"))
    assert issues(env(user_agent=ANDROID_UA, mobile=True, platform="Linux armv8l"))["platform_impossible"] == "error"
    assert "platform_impossible" not in issues(env(user_agent=WEBVIEW_UA, mobile=True, platform="Linux armv8l"))
    ch = {"brands": [{"brand": "Chromium", "version": "157"}], "platform": "macOS", "architecture": "arm64",
          "bitness": "64"}
    found = issues(env(user_agent=WIN_UA, client_hints=ch))
    assert found["ch_architecture_impossible"] == "error"  # "x86", "arm" or ""
    assert "ch_platform_impossible" not in found  # Client Hints decide the OS when both are given


def test_unusual_values_are_warnings():
    assert issues(env(user_agent=WIN_UA, device_scale_factor=1.33))["device_scale_factor_unusual"] == "warning"
    assert "device_scale_factor_unusual" not in issues(env(user_agent=WIN_UA, device_scale_factor=1.25))
    assert issues(env(user_agent=WIN_UA, hardware_concurrency=7))["hardware_concurrency_odd"] == "warning"
    assert issues(env(user_agent=ANDROID_UA, mobile=True, hardware_concurrency=32))["hardware_concurrency_mobile"]
    assert issues(env(user_agent=ANDROID_UA, mobile=True, max_touch_points=7))["max_touch_points_unusual"]


def test_keep_active_flags_focus_and_visibility_patches():
    e = env(keep_active=True)
    assert "--disable-background-timer-throttling" in emulation.chromium_flags(e)
    assert "--disable-backgrounding-occluded-windows" in emulation.chromium_flags(e)
    both = frozenset({"keep_visible", "keep_focused"})
    assert {"--lds-keep-visible", "--lds-keep-focused"} <= set(emulation.native_flags(e, both))
    assert "--lds-keep-focused" not in emulation.native_flags(e, frozenset({"keep_visible"}))
    assert emulation.native_flags(e, frozenset()) == []
    assert issues(e)["keep_active_partial"] == "warning"  # visibility and focus follow the window without them
    assert issues(e, build_patch={"features": ["keep_visible"]})["keep_active_partial"] == "warning"
    assert "keep_active_partial" not in issues(e, build_patch={"features": sorted(both)})
    assert "--disable-renderer-backgrounding" not in emulation.chromium_flags(env())


def test_fake_microphone_file_must_look_like_a_microphone(tmp_path):
    def wav(name, rate, width=2, channels=1):
        p = tmp_path / name
        with wave.open(str(p), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(b"\0" * width * channels * 100)
        return str(p)

    assert wav_issue(wav("ok.wav", 48000)) is None
    assert wav_issue(wav("phone.wav", 8000))[0] == "error"
    assert wav_issue(wav("hifi.wav", 44100, width=3))[0] == "error"
    assert wav_issue(str(tmp_path / "missing.wav"))[0] == "warning"
    bad = tmp_path / "x.wav"
    bad.write_text("not audio")
    assert wav_issue(str(bad))[0] == "error"
    found = issues(env(), fake_microphone=True, microphone_file=wav("low.wav", 22050))
    assert found["microphone_file_unrealistic"] == "error"


def test_realism_notes_name_what_a_test_would_catch():
    raw = {"webgl": {"available": True, "unmaskedRenderer": "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device))"},
           "codecs": {"h264": {"mse": False}, "aac": {"mse": False}},
           "audio": {"available": True, "sampleRate": 48000},
           "media": {"devicesBeforePermission": [{"kind": "audioinput"}]}}
    notes = {n["code"] for n in realism(env(user_agent=WIN_UA), raw)["notes"]}
    assert notes == {"webgl_software", "webgl_os_mismatch", "codecs_not_chrome", "no_audio_output"}
    real = {"webgl": {"available": True, "unmaskedRenderer": "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 "
                                                              "vs_5_0 ps_5_0, D3D11)"},
            "codecs": {"h264": {"mse": True}, "aac": {"mse": True}},
            "media": {"devicesBeforePermission": [{"kind": "audiooutput"}]}}
    assert realism(env(user_agent=WIN_UA), real)["notes"] == []


SAFARI_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 "
             "Safari/605.1.15")
CRIOS_UA = IOS_UA.replace("Mobile/15E148", "CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1")


def messages(e):
    r = validate(e, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78", host="linux"))
    return {i["code"]: (i["level"], i["message"]) for i in r.issues}


def test_a_safari_ua_on_chromium_is_an_engine_mismatch():
    for ua in (IOS_UA, SAFARI_UA, CRIOS_UA):
        found = messages(env(user_agent=ua))
        level, msg = found["engine_mismatch"]
        assert level == "warning" and "Safari/WebKit" in msg, (ua, msg)
        for surface in ("userAgentData (with this build's brands)", "getBattery", "connection", "deviceMemory",
                        "WebGL", "TLS", "navigator.vendor"):  # fmt: skip
            assert surface in msg, (surface, msg)
        assert "uadata_present" not in found  # the warning names userAgentData already
    with_vendor = messages(env(user_agent=SAFARI_UA, vendor="Apple Computer, Inc."))["engine_mismatch"][1]
    assert "navigator.vendor" not in with_vendor  # patch 0008 sets it
    for ua in (WIN_UA, ANDROID_UA, WEBVIEW_UA):
        assert "engine_mismatch" not in messages(env(user_agent=ua))


def test_client_hints_brands_are_those_chromium_browsers_send():
    ch = {"platform": "Windows"}
    for grease in ("Not_A Brand", "Not?A_Brand", "Not.A/Brand", "Not;A=Brand"):
        brands = [{"brand": "Chromium", "version": "157"}, {"brand": "Google Chrome", "version": "157"},
                  {"brand": grease, "version": "24"}]  # fmt: skip
        found = issues(env(user_agent=WIN_UA, client_hints={**ch, "brands": brands}))
        assert not {"ch_brand_unknown", "ch_brand_no_chromium"} & set(found), (grease, found)
    for own in ("Microsoft Edge", "Microsoft Edge WebView2", "Whale"):  # real embedder brands are not "unknown"
        brands = [{"brand": own, "version": "157"}, {"brand": "Chromium", "version": "157"}]
        assert "ch_brand_unknown" not in issues(env(user_agent=WIN_UA, client_hints={**ch, "brands": brands})), own
    odd = [{"brand": "Netscape", "version": "133"}, {"brand": "Not A Brand", "version": "8"}]  # the second is GREASE
    found = issues(env(user_agent=WIN_UA, client_hints={**ch, "brands": odd}))
    assert found["ch_brand_unknown"] == "warning" and found["ch_brand_no_chromium"] == "warning"
    full = [{"brand": "Chromium", "version": "157.0.8103.78"}, {"brand": "Chrome Canary", "version": "157.0.0.0"}]
    assert issues(env(user_agent=WIN_UA, client_hints={**ch, "full_version_list": full}))["ch_brand_unknown"] == "warning"


def test_the_grease_brand_follows_the_major_like_chromium():
    assert grease_brand(159) == ("Not/A)Brand", "8")
    assert grease_brand(131) == ("Not_A Brand", "24") and grease_brand(157) == ("Not-A.Brand", "99")
    ch = {"platform": "Windows", "platform_version": "15.0.0"}
    old = {"brands": [{"brand": "Chromium", "version": "{major}"}, {"brand": "Not_A Brand", "version": "24"}],
           "full_version_list": [{"brand": "Not_A Brand", "version": "24.0.0.0"}]}  # fmt: skip
    found = issues(env(user_agent=WIN_UA, client_hints={**ch, **old}))  # Chromium 131's GREASE entry
    assert found["ch_grease_wrong_for_major"] == "warning"
    assert "ch_grease_wrong_for_major" not in issues(env(user_agent=WIN_UA, client_hints={**ch, **old}), "131.0.1.2")
    right = {"brands": [{"brand": "Not-A.Brand", "version": "99"}, {"brand": "Chromium", "version": "157"}],
             "full_version_list": [{"brand": "Not-A.Brand", "version": "99.0.0.0"}]}  # fmt: skip
    assert "ch_grease_wrong_for_major" not in issues(env(user_agent=WIN_UA, client_hints={**ch, **right}))
    assert "ch_grease_wrong_for_major" not in issues(env(user_agent=WIN_UA, client_hints=ch))  # the build's own


def test_the_webview_template_leaves_its_brand_list_to_the_build():
    """The WebView preset names its brand and leaves both lists to the build, which makes them for its own major
    (patch 0060: GREASE, Chromium and "Android WebView" in Chromium's order), so a new Stable needs no edit here."""
    from pathlib import Path

    import yaml

    from lds.schemas.environment import resolve_for_build

    doc = yaml.safe_load((Path(__file__).parents[2] / "config/templates/android-webview-phone.yaml").read_text())
    e = resolve_for_build(env(**doc["environment"]), "159.0.8154.112")
    ch = e.client_hints
    assert (ch.brand, ch.brands, ch.full_version_list) == ("Android WebView", None, None)
    assert "Chrome/159.0.0.0" in e.user_agent
    assert not {"ch_grease_wrong_for_major", "ch_brand_unknown", "ch_brand_no_chromium"} & set(issues(e, "159.0.8154.112"))


def test_brand_lists_left_out_are_the_builds_own_and_need_ch_build_grease():
    e = env(user_agent=WIN_UA, client_hints={"platform": "Windows", "platform_version": "15.0.0"})
    assert e.client_hints.brands is None and e.client_hints.full_version_list is None
    meta = emulation.ua_metadata(e)
    assert "brands" not in meta and "fullVersionList" not in meta and meta["platform"] == "Windows"
    empty = env(client_hints={"brands": [], "full_version_list": [], "platform": "macOS"})
    assert emulation.ua_metadata(empty)["brands"] == []  # explicitly empty: a non-Chromium identity
    older = frozenset({"client_hints"})
    assert not [f for f in emulation.native_flags(e, older) if f.startswith("--lds-ua-metadata")]
    assert [f for f in emulation.native_flags(empty, older) if f.startswith("--lds-ua-metadata")]

    def sent(e):  # the --lds-ua-metadata document a build with ch_build_grease gets
        flag = next(f for f in emulation.native_flags(e, older | {"ch_build_grease"}) if f.startswith("--lds-ua-meta"))
        return json.loads(base64.b64decode(flag.split("=", 1)[1]))

    # patch 0001 takes the build's own only for an absent key: left to the build, the full version is absent too
    assert not {"brands", "fullVersionList", "fullVersion"} & sent(e).keys()
    assert (sent(empty)["brands"], sent(empty)["fullVersionList"], sent(empty)["fullVersion"]) == ([], [], "")
    given = env(client_hints={"full_version_list": [{"brand": "Chromium", "version": "157.0.8103.78"}]})
    assert sent(given)["fullVersion"] == "157.0.8103.78" and "brands" not in sent(given)
    ctx = {"runtime": "chromium", "isolation": "process", "build_version": "157.0.8103.78", "host": "linux"}
    r = validate(e, Context(**ctx, build_patch={"features": ["client_hints"]}))
    assert r.params["client_hints"] == "UNSUPPORTED"
    assert "ch_build_grease" in next(i["message"] for i in r.issues if i["code"] == "client_hints_unsupported")
    r = validate(e, Context(**ctx, build_patch={"features": ["client_hints", "ch_build_grease"]}))
    assert r.params["client_hints"] == "NATIVE (LDS patch)" and "client_hints_unsupported" not in str(r.issues)


@pytest.mark.parametrize(
    ("ua", "platform", "version", "ok"),
    [
        (WIN_UA, "Windows", "15.0.0", True),  # Windows 11 22H2/23H2
        (WIN_UA, "Windows", "10.0.0", True),  # Windows 10 2004-22H2
        (WIN_UA, "Windows", "10.0.19045", False),  # the build number is not what Chrome sends
        (WIN_UA, "Windows", "25.0.0", False),
        (WIN_UA, "Windows", "11.0.0", False),  # between Windows 10 (up to 10) and Windows 11 (13 and up)
        (WIN_UA, "Windows", "", False),
        (ANDROID_UA, "Android", "14.0.0", True),
        (ANDROID_UA, "Android", "9.0.0", False),  # older than Chrome 157 supports
        (WEBVIEW_UA, "Android", "14.0.0", True),  # "Android 10; K; wv": reduced, no real version
        (ANDROID_UA.replace("10; K", "13; Pixel 7"), "Android", "14.0.0", False),  # the UA names Android 13
        (ANDROID_UA.replace("10; K", "13; Pixel 7"), "Android", "13.0.0", True),
        (None, "macOS", "15.1.0", True),
        (None, "macOS", "26.0.1", True),
        (None, "macOS", "18.0.0", False),  # macOS went from 15 to 26
        (None, "macOS", "12.7.6", False),  # older than Chrome 157 supports
        (None, "Linux", "", True),  # Chrome on Linux sends an empty platform version
        (None, "Linux", "6.8.0", False),
        (None, "Chrome OS", "16093.68.0", True),  # build numbers: no range
    ],
)
def test_platform_version_is_plausible_for_the_os(ua, platform, version, ok):
    e = env(user_agent=ua, mobile=platform == "Android",
            client_hints={"platform": platform, "platform_version": version, "mobile": platform == "Android"})
    assert ("ch_platform_version_implausible" not in issues(e)) is ok
    assert "ch_platform_version_implausible" not in issues(e, snapshot=True)  # a real device's value


def test_webdriver_row_follows_the_automation_channel():
    """Without automation pages must read false (LDS's pipe is not automation), with it true (WebDriver spec)."""
    raw = {"navigator": {"webdriver": True, "userAgent": WIN_UA.replace("Chrome/", "HeadlessChrome/")}}
    a = analyze(env(), {}, raw)  # no automation channel unless said
    assert a["checks"]["webdriver"]["result"] == "mismatch" and "webdriver" in a["mismatches"]
    assert "AutomationControlled" in a["checks"]["webdriver"]["mechanism"]
    assert "headless_ua" in {n["code"] for n in a["realism"]["notes"]}
    assert analyze(env(), {}, {"navigator": {"webdriver": False}}, automation=False)["checks"]["webdriver"]["result"] == (
        "match"
    )
    automated = analyze(env(), {}, raw, automation=True)["checks"]["webdriver"]
    assert automated["result"] == "match" and automated["expected"] is True and "WebDriver" in automated["mechanism"]
    assert analyze(env(), {}, raw, automation=True)["checks"]["automation_stealth"]["result"] == "not_configured"
    stealth = analyze(env(), {}, {"navigator": {"webdriver": False}}, automation=True, stealth=True)["checks"]
    assert stealth["webdriver"]["result"] == "match" and "stealth" in stealth["webdriver"]["mechanism"]  # patch 0063
    assert stealth["automation_stealth"]["result"] == "match" and "0063" in stealth["automation_stealth"]["mechanism"]
    caught = analyze(env(), {}, raw, automation=True, stealth=True)["checks"]["webdriver"]
    assert caught["result"] == "mismatch" and caught["expected"] is False  # the mode on, yet pages read true
    assert "headless_ua" not in {n["code"] for n in realism(env(), {"navigator": {"userAgent": WIN_UA}})["notes"]}


async def test_ranges_endpoint_for_the_editor(api):
    builds = [b for b in (await api.get("/browser-builds")).json() if b["available"]]
    if not builds:
        pytest.skip("no Chromium build")
    r = await api.post("/profiles/ranges", json={"environment": {"user_agent": ANDROID_UA, "mobile": True,
                                                                  "viewport": {"width": 1}}})  # invalid draft
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["os"] == "android" and out["platform"] == ["Linux armv81", "Linux x86_64"]
    # Chrome on an Android tablet in desktop mode: a Linux x86_64 UA, Android's navigator.platform (Lenovo Yoga Tab)
    assert "Linux armv81" in NAVIGATOR_PLATFORMS["linux"]
    assert out["color_depth"] == [24, 30] and out["build"]["version"]
    for b in builds:
        mem = (await api.post("/profiles/ranges", json={"environment": {}, "browser_build_id": b["id"]})).json()
        assert mem["device_memory"][-1] == (32 if b["major"] >= 147 else 8)
