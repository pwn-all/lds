"""The full version Chrome identities send (patch 0060, ch_full_version), wow64 and Form-Factors of a captured Chrome,
and navigator.cpuPerformance (Chrome's pref)."""

import base64
import json
import re
from pathlib import Path

from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig, resolve_for_build
from lds.services import chrome_releases
from lds.services.consistency import Context, validate

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
STOCK = ["user_agent", "client_hints", "ch_build_grease", "platform", "hardware_concurrency", "device_memory",
         "color_depth", "timezone", "screen", "viewport", "ch_brand"]  # fmt: skip
BUILD = "159.0.8154.112"
UA = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Mobile Safari/537.36"


def phone(full="159.0.8154.80", form_factors=None, performance=None):
    """A Samsung A37's Google Chrome as the capture page (1.11) records it: its full version, Mobile."""
    raw = json.loads((FIXTURES / "android_chrome.json").read_text())
    major = full.split(".")[0]
    if major == "158":
        lists = [{"brand": "Chromium", "version": full}, {"brand": "Not.A/Brand", "version": "24.0.0.0"},
                 {"brand": "Google Chrome", "version": full}]  # fmt: skip
    else:
        lists = [{"brand": "Google Chrome", "version": full}, {"brand": "Not/A)Brand", "version": "8.0.0.0"},
                 {"brand": "Chromium", "version": full}]  # fmt: skip
    ua_data = {"brands": [{**b, "version": b["version"].split(".")[0]} for b in lists], "mobile": True,
               "platform": "Android", "high_entropy": {"fullVersionList": lists, "uaFullVersion": full, "wow64": False,
                                                       "model": "SM-A376B", "platformVersion": "16.0.0"}}  # fmt: skip
    obs = raw["observations"]
    obs.append({**obs[0], "category": "platform", "name": "ua_data", "value": ua_data})
    if performance is not None:
        obs.append({**obs[0], "category": "cpu", "name": "performance", "value": performance})
    for o in obs:
        if (o["category"], o["name"]) == ("platform", "user_agent"):
            o["value"] = UA.replace("159.0.0.0", f"{major}.0.0.0")
        if (o["category"], o["name"]) == ("platform", "form_factors") and form_factors is not None:
            o["value"] = form_factors
    return DeviceSnapshotDoc.model_validate(raw)


def host(*extra):
    return HostInfo("linux", {"id": "b1", "version": BUILD, "major": 159, "features": [*STOCK, *extra]}, True,
                    {"DejaVu Sans"})  # fmt: skip


def lab(snapshot, *extra):
    p = LabProfileCreate(name="p", source_snapshot_id="s1", configuration_settings={"webgl": {"identity": "host"}})
    return resolve(p, {"s1": snapshot}, host(*extra))


def rows(r):
    return {x.parameter: x for x in r.rows}


def test_the_device_lab_passes_the_captured_full_version_of_the_builds_major():
    r = lab(phone(), "ch_full_version")
    ch = r.env.client_hints
    assert (ch.brand, ch.full_version, ch.wow64) == ("Google Chrome", "159.0.8154.80", False)
    assert "the device's (159.0.8154.80)" in rows(r)["client_hints"].reason
    meta = emulation.ua_metadata(r.env) or {}
    flags = emulation.native_flags(resolve_for_build(r.env, BUILD), emulation.NATIVE_FEATURES)
    sent = json.loads(base64.b64decode(next(f for f in flags if f.startswith("--lds-ua-metadata="))[18:]))
    assert sent["fullVersion"] == "159.0.8154.80" and "fullVersionList" not in sent and "fullVersion" not in meta
    old = emulation.native_flags(resolve_for_build(r.env, BUILD), emulation.NATIVE_FEATURES - {"ch_full_version"})
    assert "fullVersion" not in json.loads(base64.b64decode(next(f for f in old if "ua-metadata" in f)[18:]))


def test_another_major_or_no_feature_gives_the_most_served_release_of_the_platform():
    r = lab(phone(full="158.0.8127.42"), "ch_full_version")
    assert r.env.client_hints.full_version is None  # resolve_for_build at launch
    served = chrome_releases.most_served(159, "android")
    assert served and served != BUILD and served in chrome_releases.released(159, "android")
    assert f"({served}, Google's version history): the device ran 158.0.8127.42" in rows(r)["client_hints"].reason
    resolved = resolve_for_build(r.env, BUILD)
    assert resolved.client_hints.full_version == served
    assert resolved.user_agent == UA
    assert resolved.client_hints.brands is None and resolved.client_hints.full_version_list is None
    r = lab(phone())
    assert r.env.client_hints.full_version is None and "no patch feature ch_full_version" in rows(r)["client_hints"].reason


def test_release_data_names_the_platform_by_its_client_hints():
    key = chrome_releases.platform_key
    assert [key("Windows", "x86", "64"), key("Windows", "arm"), key("Windows", "x86", "32")] == [
        "win64", "win_arm64", "win"]  # fmt: skip
    assert [key("macOS", "arm"), key("macOS", "x86"), key("Linux"), key("Android", user_agent="; wv)")] == [
        "mac_arm64", "mac", "linux", "webview"]  # fmt: skip
    assert chrome_releases.released(158, "android") is None and chrome_releases.most_served(159, "ios") is None
    assert BUILD in chrome_releases.released(159, "linux")  # Google shipped the build's version on Linux


def ctx(features=("client_hints", "ch_build_grease", "ch_full_version")):
    return Context(runtime="chromium", isolation="process", build_version=BUILD, host="linux",
                   build_patch={"features": list(features)})  # fmt: skip


def codes(report):
    return {i["code"]: i["level"] for i in report.issues}


def android(**ch):
    return BrowserEnvironmentConfig.model_validate({"user_agent": UA, "mobile": True, "client_hints": {
        "platform": "Android", "platform_version": "16.0.0", "mobile": True, "brand": "Google Chrome", **ch}})  # fmt: skip


def test_the_validator_knows_which_releases_google_shipped_on_the_platform():
    assert "ch_full_version_unreleased" not in codes(validate(android(), ctx()))  # the most served one by default
    shipped = chrome_releases.released(159, "android")
    assert "ch_full_version_unreleased" not in codes(validate(android(full_version=shipped[0]), ctx()))
    assert codes(validate(android(full_version="159.0.8154.999"), ctx()))["ch_full_version_unreleased"] == "warning"
    # A build without the feature sends its own version. Exercise a version absent from Android.
    older = ctx(("client_hints", "ch_build_grease"))
    older.build_version = "159.0.8154.999"
    old = codes(validate(android(), older))
    assert old["ch_full_version_unreleased"] == "warning" and old["client_hints_full_version_unsupported"]
    assert codes(validate(android(full_version="157.0.1.2"), ctx()))["ch_full_version_major"] == "error"


def test_form_factors_are_compared_with_what_chrome_derives_from_the_mobile_hint():
    assert rows(lab(phone()))["platform.form_factors"].plan == "APPLY"
    xr = rows(lab(phone(form_factors=["Mobile", "XR"])))["platform.form_factors"]
    assert xr.plan == "UNSUPPORTED" and "XR" in xr.reason


def test_cpu_performance_is_the_captured_class_else_chromes_class_for_the_threads():
    r = lab(phone(performance=2))
    assert r.env.cpu_performance == 2 and rows(r)["cpu.performance"].accuracy == "bit_exact"
    assert emulation.profile_prefs(r.env, "allow")["cpu_performance_tier_override"] == 2
    r = lab(phone())  # collector before 1.12.1: the class Chrome gives the phone's 8 threads
    row = rows(r)["cpu.performance"]
    assert (r.env.cpu_performance, row.requested, row.accuracy) == (None, 3, "class")
    assert emulation.profile_prefs(r.env, "allow")["cpu_performance_tier_override"] == 3


def test_the_release_data_is_of_the_pinned_builds_major():
    """A new major in native/chromium/VERSION needs its releases (scripts/chrome_releases.py): else every Chrome
    identity falls back to the build's own full version regardless of the platform."""
    pins = (Path(__file__).resolve().parents[2] / "native/chromium/VERSION").read_text(encoding="utf-8")
    major = int(re.search(r"CHROMIUM_VERSION=(\d+)\.", pins)[1])
    assert f"CHROMIUM_VERSION={BUILD}\n" in pins
    assert chrome_releases.released(major, "win64"), "rerun python3 -I scripts/chrome_releases.py"
