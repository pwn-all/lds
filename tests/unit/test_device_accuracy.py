"""Accuracy labels, the capture's engine-output probes and their report rows, and a
browser's own noise in a device capture, on synthetic snapshots."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from lds.devicelab import engines
from lds.devicelab.capabilities import apply_rows
from lds.devicelab.noise import NOT_REPRODUCED, browser_noise
from lds.devicelab.report import build_report
from lds.devicelab.resolve import (
    APPLIED_BY,
    APPLIED_REASON,
    BROWSER_NOISE,
    COMPARED,
    COMPARED_REASON,
    GPU_CANVAS_TEXT,
    NOT_CAPTURED,
    ON_DEVICE,
    OWN,
    PROFILE_NOISE,
    HostInfo,
    resolve,
)
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.devicelab.validator import validate_snapshot
from lds.diagnostics.service import analyze
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services import accuracy
from lds.services.consistency import Context, validate

pytestmark = pytest.mark.usefixtures("x86_host")  # the class rows of a PC with AVX2 and FMA, whatever runs this
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
FEATURES = ["user_agent", "client_hints", "ch_build_grease", "platform", "hardware_concurrency", "device_memory",
            "color_depth", "timezone", "locale", "webgl_caps", "webgl_identity", "profile_noise", "screen", "viewport",
            "max_fps", "vendor", "color_scheme", "forced_colors", "geolocation", "battery_fixed", "widevine",
            "cpu_throttling"]  # fmt: skip
LEVELS = set(accuracy.LEVELS)


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def snap(name: str, **values: Any) -> DeviceSnapshotDoc:
    """A fixture with "category.name" values replaced (None: the observation removed, as a 1.0.0 capture)."""
    d = load(name)
    for key, value in values.items():
        cat, n = key.split("__", 1)
        d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) != (cat, n)]
        if value is not None:
            d["observations"].append({"category": cat, "name": n, "value": value, "status": "available",
                                      "source": "", "method": "measurement", "note": ""})  # fmt: skip
    return DeviceSnapshotDoc.model_validate(d)


def host(webkit: bool = False, features: tuple[str, ...] = ()) -> HostInfo:
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": [*FEATURES, *features]}
    return HostInfo("linux", build, True, {"DejaVu Sans", "Roboto", "Noto Serif"}, webkit=webkit, tls=False)


def profile(**cfg: Any) -> LabProfileCreate:
    return LabProfileCreate(name="p", source_snapshot_id="s1", configuration_settings=cfg)


def rows_of(r: Any) -> dict[str, Any]:
    return {x.parameter: x for x in r.rows}


def check_row(row: Any, applied: str) -> None:
    """The invariant: a row a working mechanism applies (plan APPLY / result APPLIED, MISMATCH, INFO with one) states
    a valid accuracy; any other row states none."""
    status = getattr(row, "plan", None) or row.result
    working = status in (applied, "MISMATCH", "INFO", "WITHIN_TOLERANCE", "OUT_OF_TOLERANCE") and accuracy.working(
        row.mechanism
    )
    if working:
        assert row.accuracy in LEVELS, row
    else:
        assert row.accuracy is None, row


# ---- accuracy ------------------------------------------------------------------------------------------------------


def test_validator_params_state_their_accuracy() -> None:
    env = BrowserEnvironmentConfig.model_validate(
        {
            "user_agent": "Mozilla/5.0 (Linux; Android 10; K) Chrome/157.0.0.0 Mobile Safari/537.36",
            "client_hints": {"platform": "Android", "mobile": True},
            "screen": {"width": 412, "height": 915},
            "webgl_identity": {"mode": "masked"},
            "noise": "profile",
            "noise_seed": "0" * 32,
            "quic": False,
        }
    )
    ctx = Context("chromium", "process", "157.0.8103.78", {"features": FEATURES}, pulseaudio_available=False,
                  host="linux")  # the fonts row is a Linux host's (per-profile fontconfig)
    rep = validate(env, ctx)
    acc = rep.accuracy
    assert rep.to_dict()["accuracy"] == acc
    assert (acc["user_agent"], acc["client_hints"], acc["screen"]) == ("bit_exact",) * 3
    assert (acc["webgl_identity"], acc["noise"], acc["fonts"]) == ("class", "plausible", "class")
    assert acc["cpu_throttling_rate"] == "plausible" and acc["max_fps"] == "class"  # the device's rAF cadence
    for key, mechanism in rep.params.items():
        if key in accuracy.BY_KEY and accuracy.working(mechanism) and key not in ("webgl_identity",):
            assert acc.get(key) in LEVELS, key  # every device surface with a working mechanism
        if not accuracy.working(mechanism):
            assert key not in acc, key  # UNSUPPORTED / UNAVAILABLE: none (audio_output: no PulseAudio here)
    assert "audio_output" not in acc and rep.params["audio_output"] == "UNAVAILABLE"
    for key in ("quic", "ephemeral", "third_party_cookies", "permissions", "webrtc_policy", "block_trackers"):
        assert key not in acc, key  # not a device surface
    ident = {"mode": "device", "unmasked_renderer": "ANGLE (Qualcomm, Adreno (TM) 830, OpenGL ES 3.2)"}
    device = validate(BrowserEnvironmentConfig.model_validate({**env.model_dump(), "webgl_identity": ident}), ctx)
    assert device.accuracy["webgl_identity"] == "bit_exact"  # the captured strings themselves
    plain = BrowserEnvironmentConfig.model_validate({**env.model_dump(), "noise": "device"})
    assert "noise" not in validate(plain, ctx).accuracy  # the host's own output


@pytest.mark.parametrize("name", ["windows_chrome_nvidia", "android_chrome", "macos_safari_m1", "capture-host"])
@pytest.mark.parametrize(
    "cfg",
    [
        {},
        {"noise": "profile", "noise_seed": "1" * 32, "webgl": {"identity": "masked"}},
        {"webgl": {"identity": "device", "backend": "swiftshader"}},
    ],
)
@pytest.mark.parametrize("webkit", [False, True])
def test_every_plan_and_report_row_states_an_honest_accuracy(name: str, cfg: dict[str, Any], webkit: bool) -> None:
    doc = snap(name)
    r = resolve(profile(**cfg), {"s1": doc}, host(webkit))
    for row in r.rows:
        check_row(row, "APPLY")
    by = rows_of(r)
    if by["platform.user_agent"].plan == "APPLY":
        assert by["platform.user_agent"].accuracy == "bit_exact"
    if by["client_hints"].plan == "APPLY":
        assert by["client_hints"].accuracy == "bit_exact"
    if cfg.get("noise") == "profile" and not (webkit and doc.value("browser", "engine") == "webkit"):
        assert by["fingerprint.noise"].accuracy == "plausible"
    if r.env is None:
        return
    rep = build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)
    for row in rep["rows"]:
        from lds.devicelab.schemas import ReportRow

        check_row(ReportRow.model_validate(row), "APPLIED")


def test_gpu_identity_accuracy_follows_its_mode() -> None:
    doc = snap("windows_chrome_nvidia")
    windows = host()
    windows.host_os = "windows"  # masked: the Windows bucket, here on a Windows host
    masked = rows_of(resolve(profile(webgl={"identity": "masked"}), {"s1": doc}, windows))
    device = rows_of(resolve(profile(webgl={"identity": "device"}), {"s1": doc}, host()))
    hostmode = rows_of(resolve(profile(webgl={"identity": "host"}), {"s1": doc}, host()))
    p = "gpu.webgl.unmasked_renderer"
    assert (masked[p].plan, masked[p].accuracy) == ("APPLY", "class")  # a bucket: the class of the host's GPU
    assert (device[p].plan, device[p].accuracy) == ("APPLY", "bit_exact")  # the captured string
    assert (hostmode[p].plan, hostmode[p].accuracy) == ("UNSUPPORTED", None)


def test_capability_rows_state_accuracy_only_where_something_applies() -> None:
    for h in (host(), host(webkit=True), HostInfo("linux", None, False, set())):
        for row in apply_rows(h):
            if row["status"] == "unsupported" or not accuracy.working(row["mechanism"]):
                assert row["accuracy"] is None, row
            else:
                assert row["accuracy"] in LEVELS, row
    rows = {r["group"]: r for r in apply_rows(host())}
    assert rows["browser: user agent, Client Hints, platform"]["accuracy"] == "bit_exact"
    assert rows["fingerprint: profile noise (device, profile)"]["accuracy"] == "plausible"
    assert rows["gpu identity: unmasked vendor/renderer, WebGPU adapter info (host, masked, device)"]["accuracy"] == "class"


def test_the_cpu_class_rows_follow_the_builds_features() -> None:
    """The render and audio rows are the device class's code paths where the build has them, else unsupported."""
    groups = ("render: canvas, Math, NaN sign (the device class's code paths)",
              "audio: signal processing (the device class's code paths and libm)")  # fmt: skip
    have = {r["group"]: r for r in apply_rows(host(features=("raster_arch", "audio_arch")))}
    bare = {r["group"]: r for r in apply_rows(HostInfo("linux", {"id": "b", "major": 157, "features": []}, True, set()))}
    for g in groups:
        assert (have[g]["status"], have[g]["accuracy"]) == ("partial", "class"), have[g]
        assert (bare[g]["status"], bare[g]["accuracy"]) == ("unsupported", None), bare[g]
        assert "needs the LDS patch feature" in bare[g]["reason"], bare[g]


def test_diagnostics_checks_state_accuracy() -> None:
    env = BrowserEnvironmentConfig.model_validate(
        {"user_agent": "UA", "languages": ["de-DE"], "noise": "profile", "noise_seed": "2" * 32, "quic": False}
    )
    params = {"user_agent": "NATIVE (LDS patch)", "languages": "NATIVE", "noise": "NATIVE (LDS patch)",
              "timezone": "UNSUPPORTED"}  # fmt: skip
    raw = {"navigator": {"userAgent": "UA", "languages": ["de-DE"]}, "canvas": {"hash": "x", "audioSum": 1}}
    checks = analyze(env, params, raw)["checks"]
    assert checks["user_agent"]["accuracy"] == "bit_exact" and checks["languages"]["accuracy"] == "bit_exact"
    assert checks["noise"]["accuracy"] == "plausible"
    assert "accuracy" not in checks["timezone"]  # not configured
    assert "accuracy" not in checks["webdriver"]  # automation, not a device surface
    device = analyze(env.model_copy(update={"noise": "device"}), params, raw)["checks"]["noise"]
    assert "accuracy" not in device  # the host's own output


def test_the_ui_words_are_english() -> None:
    assert accuracy.WORDS == {"bit_exact": "bit-exact", "class": "class", "plausible": "plausible"}
    vue = (Path(__file__).resolve().parents[2] / "frontend/src/components/accuracy.ts").read_text("utf-8")  # the chip labels
    for word in accuracy.WORDS.values():
        assert word in vue


# ---- Engine output ---------------------------------------------------------------------------------------------


def session_doc(doc: DeviceSnapshotDoc, **values: Any) -> DeviceSnapshotDoc:
    d = doc.model_dump(mode="json")
    for key, value in values.items():
        cat, n = key.split("__", 1)
        next(o for o in d["observations"] if (o["category"], o["name"]) == (cat, n))["value"] = value
    return DeviceSnapshotDoc.model_validate(d)


def test_engine_output_rows_compare_the_session_with_the_device() -> None:
    doc = snap("android_chrome")
    r = resolve(profile(), {"s1": doc}, host())
    planned = rows_of(r)
    for p, (adapter, _) in COMPARED.items():
        row = planned[p]
        if doc.value(*p.split(".", 1)) is None:  # collector 1.11.0's names: not in this 1.9.0 capture
            assert (row.adapter, row.plan, row.reason) == (adapter, "NOT_REQUESTED", NOT_CAPTURED), p
            continue
        if p in APPLIED_BY and APPLIED_BY[p] != "fonts":  # the device class: a build without its feature says so
            assert (row.plan, row.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and APPLIED_BY[p] in row.reason, p
            continue
        assert (row.adapter, row.plan, row.reason, row.mechanism, row.accuracy) == (adapter, "INFO", COMPARED_REASON,
                                                                                    "", None), p  # fmt: skip
    host_like = session_doc(doc, cpu__nan_sign=255, render__canvas_geometry="0" * 64)  # an x86 host session
    assert r.env is not None
    rep = {x["parameter"]: x for x in build_report(r.rows, host_like, r.env, "157.0.8103.78", None, None)["rows"]}
    math = rep["cpu.math"]  # V8's fdlibm: the same on every platform
    assert (math["result"], math["mechanism"], math["accuracy"]) == ("APPLIED", OWN, "bit_exact")
    nan = rep["cpu.nan_sign"]
    assert (nan["result"], nan["mechanism"], nan["accuracy"]) == ("UNSUPPORTED", "UNSUPPORTED", None)
    assert "default_nan" in nan["reason"] and nan["alternative"] and (nan["source"], nan["observed"]) == (127, 255)
    geo = rep["render.canvas_geometry"]
    assert geo["result"] == "UNSUPPORTED" and "is not the device's" in geo["reason"]
    enc = rep["render.canvas_encoders"]  # equal on this synthetic pair: the class, not the device's own
    assert (enc["result"], enc["accuracy"]) == ("APPLIED", "class")
    # raster and DSP output equal on one probe proves the class only, masked audio included
    for p in COMPARED:
        if p.startswith(("render.", "audio.")):
            assert accuracy.of("", OWN, parameter=p) == "class", p
    blind = build_report(r.rows, session_doc(doc, cpu__math=None), r.env, "157.0.8103.78", None, None)["rows"]
    assert next(x for x in blind if x["parameter"] == "cpu.math")["result"] == "INFO"  # nothing observed


def test_the_device_class_rows_apply_raster_arch_and_libm_and_compare_the_session() -> None:
    """An Android Chromium device's canvas_cpu, libm_trig and offline audio rows are applied
    (--lds-raster-arch=arm64, --lds-libm=bionic, --lds-audio-arch=arm64) on a build with raster_arch, libm_bionic,
    libm_bionic_math and audio_arch, labelled the class; the session's own values decide APPLIED or MISMATCH. The
    fixture's values are the LDS build's with the switches (test_capture_page.py)."""
    from lds.runtime.browser import emulation

    doc = snap("android_chrome")
    every = ("raster_arch", "libm_bionic", "libm_bionic_math", "font_platform", "audio_arch", "default_nan")
    r = resolve(profile(), {"s1": doc}, host(features=every))
    planned = rows_of(r)
    # the font set, a Mac's emoji rules and line boxes: test_font_platform.py
    # (render.text_scripts: collector 1.13.3, not in this capture)
    # (render.canvas_text: this Pixel drew its canvas on its GPU, GPU_CANVAS_TEXT below)
    device_class = {p: k for p, k in APPLIED_BY.items() if k != "fonts" and p not in ("render.emoji_metrics",
                                                                                       "render.dom_rects",
                                                                                       "render.text_scripts",
                                                                                       "render.canvas_text")}
    for p, key in device_class.items():
        row = planned[p]
        assert (row.plan, row.mechanism, row.accuracy, row.reason) == ("APPLY", "NATIVE (LDS patch)", "class",
                                                                       APPLIED_REASON[key]), p  # fmt: skip
    assert r.env is not None and emulation.raster_arch(r.env) == "arm64" and emulation.libm(r.env) == "bionic"
    assert {"--lds-raster-arch=arm64", "--lds-libm=bionic"} <= set(
        emulation.native_flags(r.env, frozenset({"raster_arch", "libm_bionic"}))
    )
    rep = {x["parameter"]: x for x in build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)["rows"]}
    for p in device_class:  # a session that shows the device's values
        assert (rep[p]["result"], rep[p]["mechanism"], rep[p]["accuracy"]) == ("APPLIED", "NATIVE (LDS patch)", "class")
    # a phone whose canvas_geometry is not its CPU canvas's drew that canvas on its GPU: its text pixels are
    # that GPU's (UNSUPPORTED); one whose canvas is its CPU's keeps the text row compared with the device
    text = planned["render.canvas_text"]
    assert (text.plan, text.reason, text.alternative) == ("UNSUPPORTED", GPU_CANVAS_TEXT, ON_DEVICE)
    cpu_drawn = snap("android_chrome", render__canvas_geometry=doc.value("render", "canvas_cpu")["geometry"])
    text = rows_of(resolve(profile(), {"s1": cpu_drawn}, host(features=every)))["render.canvas_text"]
    assert (text.plan, text.reason, text.accuracy) == ("APPLY", APPLIED_REASON["font_platform"], "class")
    host_like = session_doc(doc, render__canvas_cpu={"geometry": "0" * 64, "blend": "1" * 64, "readback": "2" * 64},
                            cpu__libm_trig="3" * 64)  # fmt: skip
    rep = {x["parameter"]: x for x in build_report(r.rows, host_like, r.env, "157.0.8103.78", None, None)["rows"]}
    assert {rep[p]["result"] for p in ("render.canvas_cpu", "cpu.libm_trig")} == {"MISMATCH"}
    noisy = rows_of(resolve(profile(noise="profile", noise_seed="3" * 32), {"s1": doc},
                            host(features=("raster_arch", "libm_bionic"))))  # fmt: skip
    cpu_row = noisy["render.canvas_cpu"]  # the noise lies over the class's raster; its readback is compared
    assert (cpu_row.plan, cpu_row.requested) == ("APPLY", {"readback": doc.value("render", "canvas_cpu")["readback"]})
    assert noisy["cpu.libm_trig"].plan == "APPLY"  # DOMMatrix is no readout: noise leaves it alone
    safari = rows_of(resolve(profile(), {"s1": snap("macos_safari_m1", render__canvas_cpu={"geometry": "x"})},
                             host(features=("raster_arch", "libm_bionic"))))  # fmt: skip
    assert safari["render.canvas_cpu"].reason == COMPARED_REASON  # CoreGraphics: LDS applies no class there


def test_a_capture_without_the_probes_asks_for_a_recapture_and_profile_noise_is_not_compared() -> None:
    old = snap("android_chrome", render__canvas_geometry=None, cpu__math=None)
    by = rows_of(resolve(profile(), {"s1": old}, host()))
    assert (by["render.canvas_geometry"].plan, by["render.canvas_geometry"].reason) == ("NOT_REQUESTED", NOT_CAPTURED)
    noisy = rows_of(resolve(profile(noise="profile", noise_seed="3" * 32), {"s1": snap("android_chrome")},
                            host(features=("font_platform", "audio_arch"))))  # fmt: skip
    for p in ("render.canvas_geometry", "render.canvas_text", "audio.offline_render_hash", "audio.compressor_sum"):
        assert (noisy[p].plan, noisy[p].reason) == ("INFO", PROFILE_NOISE), p
    assert noisy["cpu.math"].reason == COMPARED_REASON  # not a readout: noise does not touch it


def test_webkit_report_compares_the_capture_pages_output_on_webkit() -> None:
    doc = snap("macos_safari_m1")
    r = resolve(profile(), {"s1": doc}, host(webkit=True))
    env = r.env.model_dump(mode="json", exclude_none=True) if r.env else {}
    docs = dict.fromkeys(("platform", "browser"), doc)
    expect = engines.webkit_expectations(docs)
    seen = {**{p: v for p, v in expect.items() if p != "apis"}, "apis": {}}
    engine = session_doc(doc, cpu__nan_sign=255)  # the capture page on WebKitGTK on x86
    assert engines.wants_capture(r.rows)
    rep = {x["parameter"]: x for x in engines._report(r.rows, env, expect, seen, {}, captured=engine)["rows"]}
    assert rep["cpu.nan_sign"]["result"] == "UNSUPPORTED" and rep["cpu.math"]["result"] == "APPLIED"
    assert rep["render.canvas_noise"]["result"] == "INFO" and rep["render.canvas_noise"]["mechanism"]
    failed = engines._report(r.rows, env, expect, seen, {}, captured="the runner crashed")["rows"]
    row = next(x for x in failed if x["parameter"] == "cpu.math")
    assert row["result"] == "INFO" and "the runner crashed" in row["reason"] and row["mechanism"]


# ---- The browser's own noise -----------------------------------------------------------------------------------


def test_a_macs_safari_captured_with_its_fingerprinting_protection_runs_webkits_own() -> None:
    """WebKit 0087: Safari 26+ has its advanced fingerprinting protection on for all browsing; a Mac's
    Safari captured with it (the known-answer probes read back changed) gets WebKit's own protection
    (LDS_FINGERPRINTING_PROTECTIONS) where the prefix has it: its noise is the session's, never the profile's static
    noise on top; whether the readouts are noised is compared (APPLIED), not the random salt's values."""
    noisy = {"render__canvas_noise": {"exact": False, "changed": 768, "repeat_same": True},
             "audio__noise": {"exact": False, "max_deviation": 0.0007, "repeat_same": False}}  # fmt: skip
    doc = snap("macos_safari_m1", **noisy)
    feats = frozenset({"fingerprinting_protections"})
    on = HostInfo("linux", None, True, {"DejaVu Sans"}, webkit=True, tls=False, webkit_features=feats)
    r = resolve(profile(noise="profile", noise_seed="3" * 32), {"s1": doc}, on)
    by = rows_of(r)
    env = r.env.model_dump(mode="json", exclude_none=True) if r.env else {}
    assert by["fingerprint.noise"].plan == "NOT_REQUESTED" and env.get("noise") != "profile"
    for p in BROWSER_NOISE:
        assert by[p].plan == "INFO" and by[p].mechanism == engines.PATCHED and "0087" in by[p].reason, p
    assert engines.webkit_device(dict.fromkeys(("platform", "browser", "render", "audio"), doc))["fingerprinting_protections"]
    docs = dict.fromkeys(("platform", "browser"), doc)
    seen = session_doc(doc, render__canvas_noise={"exact": False, "changed": 801, "repeat_same": True},
                       audio__noise={"exact": False, "max_deviation": 0.0005, "repeat_same": False})  # fmt: skip
    rep = {x["parameter"]: x for x in engines._report(r.rows, env, engines.webkit_expectations(docs), {}, {}, captured=seen,
                                                      features=feats, patched=engines.engine_output_patches(docs, feats))["rows"]}  # fmt: skip
    assert rep["render.canvas_noise"]["result"] == "APPLIED" and rep["audio.noise"]["result"] == "APPLIED"
    off = rows_of(resolve(profile(noise="profile", noise_seed="3" * 32), {"s1": doc}, host(webkit=True)))
    assert off["fingerprint.noise"].plan != "NOT_REQUESTED" and NOT_REPRODUCED in off["render.canvas_noise"].reason
    clean = rows_of(resolve(profile(), {"s1": snap("macos_safari_m1")}, on))
    assert clean["render.canvas_noise"].mechanism != engines.PATCHED  # a capture without it: no protection


def test_an_iphones_safari_captured_with_its_fingerprinting_protection_runs_it_on_a_0103_prefix() -> None:
    """WebKit 0103: an iPhone's Safari 27.2 noises canvas and audio itself
    (two captures); its protection runs only where the prefix has iOS's screen rule (fingerprinting_protections_ios): 0087
    alone would give the viewport as the screen, a Mac's rule."""
    from lds.runtime import webkit

    noisy = {"render__canvas_noise": {"exact": False, "changed": 672, "repeat_same": True},
             "audio__noise": {"exact": False, "max_deviation": 0.0006, "repeat_same": False}}  # fmt: skip
    doc = snap("macos_safari_m1", platform__os_family="ios", **noisy)
    docs = dict.fromkeys(("platform", "browser", "render", "audio"), doc)
    assert engines.safari_protection(docs) == "ios" and engines.safari_protection({"platform": snap("macos_safari_m1")}) == ""
    assert engines.webkit_device(docs)["fingerprinting_protections"] == "ios"
    for feats, want in ((frozenset({"fingerprinting_protections"}), False),
                        (frozenset({"fingerprinting_protections", "fingerprinting_protections_ios"}), True)):  # fmt: skip
        on = HostInfo("linux", None, True, {"DejaVu Sans"}, webkit=True, tls=False, webkit_features=feats)
        by = rows_of(resolve(profile(noise="profile", noise_seed="3" * 32), {"s1": doc}, on))
        assert (by["fingerprint.noise"].plan == "NOT_REQUESTED") is want, feats
        assert (by["render.canvas_noise"].mechanism == engines.PATCHED) is want, feats
        env = webkit.device_env({"fingerprinting_protections": "ios"}, feats)
        assert env.get("LDS_FINGERPRINTING_PROTECTIONS") == ("ios" if want else None)
    assert webkit.device_env({"fingerprinting_protections": True}, {"fingerprinting_protections"}) == {
        "LDS_FINGERPRINTING_PROTECTIONS": "1"}  # a Mac's, as before


def test_known_answer_probes_and_markers_recognise_the_browsers_noise() -> None:
    clean = snap("macos_safari_m1")
    assert browser_noise(clean) == {}
    safari = snap("macos_safari_m1", render__canvas_noise={"exact": False, "changed": 412, "repeat_same": True},
                  audio__noise={"exact": False, "max_deviation": 0.0004, "repeat_same": False})  # fmt: skip
    found = browser_noise(safari)
    assert set(found) == {"canvas", "audio"} and "Safari's fingerprinting protection" in found["canvas"]
    apis = {**clean.value("capabilities", "apis"), "brave": True}
    brave_old = snap("windows_chrome_nvidia", capabilities__apis=apis, render__canvas_noise=None, audio__noise=None)
    assert set(browser_noise(brave_old)) == {"canvas", "audio"}  # no probe: Brave farbles unless Shields are down
    shields_down = snap("windows_chrome_nvidia", capabilities__apis=apis)  # its probes read back exactly
    assert browser_noise(shields_down) == {}


def test_other_captures_of_the_same_browser_show_noise_where_no_probe_ran() -> None:
    """As a MacBook: Chrome 157 three times with one audio hash, Brave (no marker, collector 1.0.0) twice with
    two others; a capture of another browser version is not compared."""

    def capture(hash_: str, version: str = "157.0.0.0") -> DeviceSnapshotDoc:
        return snap("windows_chrome_nvidia", audio__offline_render_hash=hash_, audio__noise=None,
                    render__canvas_noise=None, browser__version=version)  # fmt: skip

    chrome = [capture("7a79"), capture("7a79"), capture("7a79")]
    brave = [capture("1ba0"), capture("28e3")]
    every = [*chrome, *brave]
    assert browser_noise(chrome[0], every) == {}
    assert "varies between 5 captures" in browser_noise(brave[0], every)["audio"]
    assert "canvas" not in browser_noise(brave[0], every)  # its canvas values agree
    assert browser_noise(capture("1ba0", "158.0.0.0"), every) == {}  # another version: no evidence
    two = [capture("aa"), capture("bb")]
    assert browser_noise(two[0], two) and browser_noise(two[1], two)  # no two agree: neither is trusted
    tie = [capture("aa"), capture("aa"), capture("bb"), capture("bb")]
    assert all(browser_noise(c, tie) for c in tie)  # two values twice each: no majority, none trusted


def test_a_noised_capture_is_marked_in_the_snapshot_plan_and_report() -> None:
    doc = snap("macos_safari_m1", audio__noise={"exact": False, "max_deviation": 0.0003, "repeat_same": False})
    rep = validate_snapshot(doc)
    issue = next(i for i in rep.issues if i.code == "browser_noise")
    assert issue.severity == "warning" and issue.parameter == "audio.noise" and "audio.offline_render_hash" in issue.hint
    r = resolve(profile(), {"s1": doc}, host())  # noise from the snapshot itself (no other captures given)
    by = rows_of(r)
    for p in ("audio.offline_render_hash", "audio.compressor_sum"):
        assert by[p].plan == "INFO" and by[p].reason.startswith("not the device's own value"), p
    assert by["render.canvas_geometry"].reason == COMPARED_REASON  # canvas readouts were exact
    kat = by["audio.noise"]
    assert kat.plan == "INFO" and NOT_REPRODUCED in kat.reason and kat.parameter in BROWSER_NOISE
    noised = {"s1": {"canvas": "differs between captures"}}  # Registry.browser_noise with the device's captures
    by = rows_of(resolve(profile(), {"s1": doc}, host(), noised))
    assert by["render.canvas_geometry"].plan == "INFO" and "differs between captures" in by["render.canvas_geometry"].reason
    assert by["audio.offline_render_hash"].reason == COMPARED_REASON  # what the caller found replaces the doc's
    assert r.env is not None
    out = build_report(r.rows, copy.deepcopy(doc), r.env, "157.0.8103.78", None, None)["rows"]
    assert next(x for x in out if x["parameter"] == "audio.compressor_sum")["result"] == "INFO"


def test_an_android_libm_hash_this_chromium_does_not_produce_is_unsupported() -> None:
    """An earlier Chromium generation's DOMMatrix hash is not this build's Android class."""
    from lds.devicelab.resolve import ANDROID_CLASS_REASON, ANDROID_LIBM_TRIG

    every = ("raster_arch", "libm_bionic", "libm_bionic_math", "font_platform", "audio_arch", "default_nan")
    same = rows_of(resolve(profile(), {"s1": snap("android_chrome")}, host(features=every)))
    assert same["cpu.libm_trig"].plan == "APPLY" and same["cpu.libm_trig"].source == ANDROID_LIBM_TRIG
    other = snap("android_chrome", cpu__libm_trig="a26caf3ddee271ff3627b9366b8f14c74add270ce5783507ce47e18925264ef2")
    row = rows_of(resolve(profile(), {"s1": other}, host(features=every)))["cpu.libm_trig"]
    assert (row.plan, row.reason) == ("UNSUPPORTED", ANDROID_CLASS_REASON)
    # a Chrome 157+ capture with another hash is not an earlier generation's: it stays APPLY, its MISMATCH shown
    ua = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36"
    newer = snap("android_chrome", cpu__libm_trig="a26caf3ddee271ff3627b9366b8f14c74add270ce5783507ce47e18925264ef2",
                 platform__user_agent=ua, browser__version="158.0.7790.12")  # fmt: skip
    assert rows_of(resolve(profile(), {"s1": newer}, host(features=every)))["cpu.libm_trig"].plan == "APPLY"
    # Samsung Internet's own version (29) is not its Chromium's: the User-Agent's Chrome/136 is
    samsung = ua.replace("Chrome/158.0.0.0", "SamsungBrowser/29.0 Chrome/136.0.0.0")
    sam = snap("android_chrome", cpu__libm_trig="a26caf3ddee271ff3627b9366b8f14c74add270ce5783507ce47e18925264ef2",
               platform__user_agent=samsung, browser__version="29.0")  # fmt: skip
    assert rows_of(resolve(profile(), {"s1": sam}, host(features=every)))["cpu.libm_trig"].plan == "UNSUPPORTED"
