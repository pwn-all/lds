"""The default NaN of the device's CPU (patch 0036, --lds-arm-default-nan, feature default_nan) for every profile:
derived from the identity, or in Device Lab from the snapshot's own measurement (cpu.nan_sign: 127 is ARM's, 255
x86's), passed only on a build with the feature, reported with mechanism and accuracy, checked against the session.
The browser side: tests/integration/test_native_default_nan.py."""

import pytest

from lds.devicelab import engines
from lds.devicelab.report import build_report
from lds.devicelab.resolve import APPLIED_REASON, COMPARED_REASON, OWN, resolve
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig, ClientHints
from lds.services.consistency import Context, validate
from tests.unit.test_device_accuracy import host, profile, rows_of, session_doc, snap
from tests.unit.test_raster_arch import ANDROID_UA, IPHONE_UA, MAC_UA, WIN_UA

NAN = frozenset({"default_nan"})
SWITCH = "--lds-arm-default-nan"
pytestmark = pytest.mark.usefixtures("x86_host")  # the switch is an x86 host's (an arm64 one needs none)


def env(**kw) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig(**kw)


def ctx(features=NAN) -> Context:
    return Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                   build_patch={"features": sorted(features)})  # fmt: skip


@pytest.mark.parametrize(
    ("kw", "nan"),
    [
        ({"user_agent": ANDROID_UA}, "arm"),
        ({"client_hints": ClientHints(platform="Android", mobile=True)}, "arm"),
        ({"user_agent": IPHONE_UA}, "arm"),  # an iPhone's CPU, whatever engine the profile runs
        ({"user_agent": MAC_UA, "client_hints": ClientHints(platform="macOS", architecture="arm")}, "arm"),
        ({"user_agent": MAC_UA, "client_hints": ClientHints(platform="macOS", architecture="x86")}, "x86"),
        ({"user_agent": WIN_UA}, "x86"),
        ({"user_agent": WIN_UA, "client_hints": ClientHints(platform="Windows", architecture="arm")}, "arm"),
        ({}, "x86"),  # the build's own Linux identity
        ({"user_agent": ANDROID_UA, "raster_arch": "x64-ml3"}, "arm"),  # the raster choice is not the CPU's NaN
        ({"user_agent": ANDROID_UA, "default_nan": "x86"}, "x86"),  # the profile's choice (an x86 Android device)
    ],
)
def test_every_identity_gets_its_cpus_default_nan(kw, nan, linux_gpu_host):  # {}: a Linux host's own
    e = env(**kw)
    assert emulation.default_nan(e) == nan
    assert (SWITCH in emulation.native_flags(e, NAN)) == (nan == "arm")
    assert SWITCH not in emulation.native_flags(e, frozenset())  # a build without the patch never gets it


def test_rows_say_the_mechanism_and_the_accuracy():
    android = validate(env(user_agent=ANDROID_UA), ctx())
    assert (android.params["default_nan"], android.accuracy["default_nan"]) == ("NATIVE (LDS patch)", "class")
    assert {i["code"]: i["level"] for i in android.issues}["default_nan"] == "info"
    own = validate(env(user_agent=WIN_UA), ctx())  # x86's NaN is this host's: nothing to apply
    assert (own.params["default_nan"], own.accuracy["default_nan"]) == ("NATIVE", "bit_exact")
    assert "default_nan" not in {i["code"] for i in own.issues}
    old = validate(env(user_agent=ANDROID_UA), ctx(frozenset()))
    assert old.params["default_nan"] == "UNSUPPORTED" and "default_nan" not in old.accuracy
    assert {i["code"]: i["level"] for i in old.issues}["default_nan_unsupported"] == "warning"


def test_the_snapshots_measurement_sets_it_and_the_session_is_checked():
    """An ARM device's 127 plans --lds-arm-default-nan (class) and the report compares the session's value; an x86
    device's 255 is this host's own value; the device's measurement wins over the identity."""
    doc = snap("android_chrome")  # cpu.nan_sign 127
    r = resolve(profile(), {"s1": doc}, host(features=tuple(NAN)))
    row = rows_of(r)["cpu.nan_sign"]
    assert (row.plan, row.requested, row.mechanism, row.accuracy, row.reason) == (
        "APPLY", 127, "NATIVE (LDS patch)", "class", APPLIED_REASON["default_nan"])  # fmt: skip
    assert r.env is not None and r.env.default_nan == "arm" and SWITCH in emulation.native_flags(r.env, NAN)
    rep = {x["parameter"]: x for x in build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)["rows"]}
    assert (rep["cpu.nan_sign"]["result"], rep["cpu.nan_sign"]["accuracy"]) == ("APPLIED", "class")
    host_like = session_doc(doc, cpu__nan_sign=255)  # the switch did not reach V8
    rep = {x["parameter"]: x for x in build_report(r.rows, host_like, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["cpu.nan_sign"]["result"] == "MISMATCH"

    old = rows_of(resolve(profile(), {"s1": doc}, host()))["cpu.nan_sign"]  # a build without the feature
    assert (old.plan, old.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and "default_nan" in old.reason

    win = resolve(profile(), {"s1": snap("windows_chrome_nvidia")}, host(features=tuple(NAN)))  # 255
    row = rows_of(win)["cpu.nan_sign"]
    assert (row.plan, row.reason) == ("INFO", COMPARED_REASON) and win.env is not None and win.env.default_nan == "x86"
    rep = {x["parameter"]: x for x in build_report(win.rows, snap("windows_chrome_nvidia"), win.env, "157.0.8103.78",
                                                    None, None)["rows"]}  # fmt: skip
    assert (rep["cpu.nan_sign"]["result"], rep["cpu.nan_sign"]["mechanism"]) == ("APPLIED", OWN)

    x86_android = resolve(profile(), {"s1": snap("android_chrome", cpu__nan_sign=255)}, host(features=tuple(NAN)))
    assert x86_android.env is not None and SWITCH not in emulation.native_flags(x86_android.env, NAN)


def test_a_safari_device_gets_arms_nan_on_chromium_and_webkit_checks_its_own():
    """The CPU's NaN does not depend on the engine: a Mac's Safari capture (127) plans it for a Chromium session; a
    legacy WebKit library reports the comparison with its own JavaScriptCore."""
    doc = snap("macos_safari_m1")
    chromium = rows_of(resolve(profile(), {"s1": doc}, host(features=tuple(NAN))))["cpu.nan_sign"]
    assert (chromium.plan, chromium.mechanism) == ("APPLY", "NATIVE (LDS patch)")
    r = resolve(profile(), {"s1": doc}, host(webkit=True, features=tuple(NAN)))
    row = rows_of(r)["cpu.nan_sign"]
    assert (row.plan, row.reason) == ("INFO", COMPARED_REASON)
    env = r.env.model_dump(mode="json", exclude_none=True) if r.env else {}
    expect = engines.webkit_expectations(dict.fromkeys(("platform", "browser"), doc))
    seen = {**{p: v for p, v in expect.items() if p != "apis"}, "apis": {}}
    engine = session_doc(doc, cpu__nan_sign=255)  # JavaScriptCore on this x86 host
    rep = {x["parameter"]: x for x in engines._report(r.rows, env, expect, seen, {}, captured=engine)["rows"]}
    assert (rep["cpu.nan_sign"]["result"], rep["cpu.nan_sign"]["observed"]) == ("UNSUPPORTED", 255)
