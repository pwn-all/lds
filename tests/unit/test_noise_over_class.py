"""Profile noise v2 over the platform modes: the validator says which surfaces the noise
lies over the device class's output and which over this host's; Device Lab keeps checking a noised session against
the snapshot on what the noise leaves (render.canvas_cpu's getImageData readback, audio.offline_render_masked). The
browser side: tests/integration/test_native_noise_modes.py."""

import pytest

from lds.devicelab.report import build_report
from lds.devicelab.resolve import NOT_CAPTURED, PROFILE_NOISE, resolve
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import Context, validate
from tests.unit.test_device_accuracy import host, profile, rows_of, session_doc, snap
from tests.unit.test_raster_arch import ANDROID_UA, V4, WIN_UA

EVERY = ("profile_noise", "raster_arch", "libm_bionic", "libm_bionic_math", "font_platform", "audio_arch")
SEED = "3" * 32


@pytest.fixture(autouse=True)
def cpu(monkeypatch):
    monkeypatch.setattr(emulation, "host_cpu_flags", lambda: V4 | {"avx", "sse4_1"})


def issues(ua: str, features=EVERY, **kw) -> dict[str, str]:
    env = BrowserEnvironmentConfig(user_agent=ua, noise="profile", noise_seed=SEED, **kw)
    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                  build_patch={"features": sorted(features)})  # fmt: skip
    return {i["code"]: i["message"] for i in validate(env, ctx).issues}


def test_the_validator_says_what_the_noise_lies_over():
    android = issues(ANDROID_UA)
    over = android["noise_over_class"]
    for what in ("canvas drawn on the CPU", "offline audio", "text parameters", "skcms", "; WebGL (SwiftShader"):
        assert what in over, what
    assert "drawn on the GPU" not in over  # the class draws every 2D canvas on the CPU
    host_raster = issues(ANDROID_UA, host_classes=["raster"])
    assert "the 2D canvas, drawn on the GPU (its raster left to this host)" in host_raster["noise_over_class"]
    assert "raster_host_swiftshader" in host_raster and "2x2 arc" in host_raster["raster_host_swiftshader"]
    assert "raster_host_swiftshader" not in android
    on_gpu = issues(ANDROID_UA, webgl="gpu")["noise_over_class"]  # this host's GPU draws them, as Chrome's does
    assert "; the 2D canvas, drawn on this host's GPU, and WebGL (SwiftShader or this GPU)" in on_gpu
    assert "noise_over_host" not in android and "reciprocal" not in over
    assert "on any x86-64 host with this build and font set" in over and "plausible" not in over  # bionic's libm
    # audio of a Windows identity, or of Android without bionic's whole libm, is plausible (consistency.audio_class),
    # and so are Windows' text parameters
    audio, text = "offline audio (--lds-audio-arch)", "text parameters (--lds-font-platform)"
    no_math = tuple(f for f in EVERY if f != "libm_bionic_math")
    for ua, features, plausible in ((WIN_UA, EVERY, f"{audio}, {text}"), (ANDROID_UA, no_math, audio)):
        cls, loose = issues(ua, features)["noise_over_class"].split("; over ", 1)
        assert "canvas drawn on the CPU" in cls and not any(what in cls for what in plausible.split(", ")), ua
        assert loose.startswith(plausible + ", it lies over this build's code paths with this host's libm, plausible")
        assert "only with this build, font set and the same C library" in cls, ua  # this host's libm: not every host's
    assert "every 2D canvas is drawn on the CPU" in issues(ANDROID_UA, portable_rendering=True)["noise_over_class"]
    assert "reciprocal estimates" in issues(WIN_UA)["noise_over_class"]  # x64-ml3: RCPPS is the CPU vendor's
    old = issues(ANDROID_UA, features=("profile_noise", "font_platform"))
    assert "canvas drawn on the CPU" in old["noise_over_host"] and "offline audio" in old["noise_over_host"]
    assert "text parameters" in old["noise_over_class"]
    assert "noise_over_class" not in issues(ANDROID_UA, features=("profile_noise",))
    plain = BrowserEnvironmentConfig(user_agent=ANDROID_UA)  # device mode: nothing to say about the noise
    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                  build_patch={"features": sorted(EVERY)})  # fmt: skip
    assert not {"noise_over_class", "noise_over_host"} & {i["code"] for i in validate(plain, ctx).issues}


def test_a_canvas_is_said_to_be_on_the_gpu_only_where_one_draws_it():
    def said(hardware: bool, **kw) -> dict[str, str]:
        env = BrowserEnvironmentConfig(user_agent=ANDROID_UA, noise="profile", noise_seed=SEED, webgl="gpu", **kw)
        ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                      build_patch={"features": sorted(EVERY)}, gpu_baseline={"gpu.hardware": hardware})  # fmt: skip
        return {i["code"]: i["message"] for i in validate(env, ctx).issues}

    both = said(True)
    assert both["host_gpu_rendering"].startswith("WebGL and the 2D canvas render on this ")
    assert "the 2D canvas, drawn on this host's GPU" in both["noise_over_class"]
    portable = said(True, portable_rendering=True)  # the launch turns the accelerated canvas off
    assert portable["host_gpu_rendering"].startswith("WebGL renders on this ")
    assert "every 2D canvas is drawn on the CPU" in portable["noise_over_class"]
    gpuless = said(False)
    assert "webgl_no_gpu" in gpuless and "host_gpu_rendering" not in gpuless
    assert "drawn on" not in gpuless["noise_over_class"].replace("canvas drawn on the CPU", "")


def test_device_lab_compares_what_the_noise_leaves():
    """Under noise the exports and the full render are the profile's, not the device's; the getImageData readback and
    the render's upper 24 bits of each sample are the class's and are compared with the snapshot."""
    doc = snap("android_chrome")
    r = resolve(profile(noise="profile", noise_seed=SEED), {"s1": doc}, host(features=EVERY))
    rows = rows_of(r)
    cpu_row, masked = rows["render.canvas_cpu"], rows["audio.offline_render_masked"]
    readback = doc.value("render", "canvas_cpu")["readback"]
    assert (cpu_row.plan, cpu_row.requested, cpu_row.accuracy) == ("APPLY", {"readback": readback}, "class")
    assert "getImageData readback" in cpu_row.reason
    assert (masked.plan, masked.requested, masked.mechanism, masked.accuracy) == (
        "APPLY", doc.value("audio", "offline_render_masked"), "NATIVE (LDS patch)", "class")  # fmt: skip
    for p in ("audio.offline_render_hash", "audio.compressor_sum", "render.canvas_text"):
        assert (rows[p].plan, rows[p].reason) == ("INFO", PROFILE_NOISE), p
    assert r.env is not None
    noised = session_doc(
        doc,
        audio__offline_render_hash="1a8a2282" + "0" * 56,
        render__canvas_cpu={"geometry": "0" * 64, "blend": "1" * 64, "readback": readback},
    )  # exports noised, the raster the class's
    rep = {x["parameter"]: x for x in build_report(r.rows, noised, r.env, "157.0.8103.78", None, None)["rows"]}
    for p in ("render.canvas_cpu", "audio.offline_render_masked"):
        assert (rep[p]["result"], rep[p]["accuracy"]) == ("APPLIED", "class"), p
    host_like = session_doc(
        noised,
        audio__offline_render_masked="deae71ae" + "0" * 56,
        render__canvas_cpu={"geometry": "0" * 64, "blend": "1" * 64, "readback": "2" * 64},
    )  # this host's code paths under the noise
    rep = {x["parameter"]: x for x in build_report(r.rows, host_like, r.env, "157.0.8103.78", None, None)["rows"]}
    assert {rep[p]["result"] for p in ("render.canvas_cpu", "audio.offline_render_masked")} == {"MISMATCH"}
    plain = rows_of(resolve(profile(), {"s1": doc}, host(features=EVERY)))  # no noise: the whole value is compared
    assert plain["render.canvas_cpu"].requested == doc.value("render", "canvas_cpu")


def test_keyed_pairs_leave_no_masked_render_to_compare():
    """profile_noise_v4 (patch 0095, comparison 9e LK6): no mask of the low bits gives the class's render back, so
    audio.offline_render_masked is not compared under the noise; the rows and the validator say what masking gives."""
    doc = snap("android_chrome")
    on = profile(noise="profile", noise_seed=SEED)
    rows = rows_of(resolve(on, {"s1": doc}, host(features=(*EVERY, "profile_noise_v4"))))
    assert (rows["audio.offline_render_masked"].plan, rows["audio.offline_render_masked"].reason) == (
        "INFO", PROFILE_NOISE)  # fmt: skip
    assert "no mask of low bits" in rows["fingerprint.noise"].reason
    assert "masks the low bits can recover" in rows_of(resolve(on, {"s1": doc}, host(features=EVERY)))[
        "fingerprint.noise"].reason  # fmt: skip
    assert "no mask of low bits" in issues(ANDROID_UA, features=(*EVERY, "profile_noise_v4"))["noise_profile"]
    assert "masks the low bits can recover" in issues(ANDROID_UA)["noise_profile"]


def test_a_capture_before_collector_1_4_asks_for_a_recapture():
    old = rows_of(resolve(profile(noise="profile", noise_seed=SEED),
                          {"s1": snap("android_chrome", audio__offline_render_masked=None)}, host(features=EVERY)))  # fmt: skip
    assert (old["audio.offline_render_masked"].plan, old["audio.offline_render_masked"].reason) == (
        "NOT_REQUESTED", NOT_CAPTURED)  # fmt: skip


def test_with_noise_on_get_image_data_the_readback_is_not_compared():
    """The the opt-in (patch 0059): the getImageData readback carries the profile's noise too, so
    render.canvas_cpu has nothing the noise leaves; on a build without the feature it stays exact and compared."""
    doc = snap("android_chrome")
    on = profile(noise="profile", noise_seed=SEED, noise_readback=True)
    cpu_row = rows_of(resolve(on, {"s1": doc}, host(features=(*EVERY, "profile_noise_readback"))))["render.canvas_cpu"]
    assert (cpu_row.plan, cpu_row.reason, cpu_row.accuracy) == ("INFO", PROFILE_NOISE, None)
    exact = rows_of(resolve(on, {"s1": doc}, host(features=EVERY)))["render.canvas_cpu"]
    assert exact.plan == "APPLY" and "getImageData readback" in exact.reason
