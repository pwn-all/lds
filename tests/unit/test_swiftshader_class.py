"""In the backend: SwiftShader as the device's GPU class. Its raised limits (patch 0023) are
planned and turned on at launch when a profile's limits are above the stock ones; the device's mediump/lowp class
(binary16 for mobile GPUs, highp for desktop and Apple ones, patch 0024) from the capture's measurement or its
precision report, with the plan row, the switches, the validator and the report's check of the session's capture;
the GPU 2D canvas row (plausible). The effect in the browser: tests/integration/test_native_swiftshader.py."""

import json

from lds.devicelab.report import build_report
from lds.devicelab.resolve import COMPARED, GPU_CANVAS, computed_bits, precision_class
from lds.devicelab.schemas import DeviceSnapshotDoc
from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import Context, validate
from tests.unit.test_webgl_device_caps import (
    ANGLE,
    PIXEL_LIMITS,
    PIXEL_LIMITS2,
    PIXEL_PRECISION,
    host,
    no_gpu,
    pixel,
    plan,
)

NEW = ["swiftshader_limits", "swiftshader_fp16", "angle_precision_highp"]
ALL = [*ANGLE, *NEW]
APPLE = {k: [127, 127, 23] if k.endswith("FLOAT") else [31, 30, 0] for k in PIXEL_PRECISION}
HIGHP = computed_bits("highp")  # what an Apple or desktop GPU measures (the android fixture measured binary16)
ANDROID_UA = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile"


def with_obs(doc: DeviceSnapshotDoc, **values) -> DeviceSnapshotDoc:
    """`doc` with observations added or replaced ("category:name" -> value)."""
    d = json.loads(doc.model_dump_json())
    keep = [o for o in d["observations"] if f"{o['category']}:{o['name']}" not in values]
    for key, v in values.items():
        cat, name = key.split(":")
        keep.append({"category": cat, "name": name, "value": v, "status": "available", "source": "test",
                     "method": "measurement", "note": ""})  # fmt: skip
    return DeviceSnapshotDoc.model_validate({**d, "observations": keep})


def flags(env: BrowserEnvironmentConfig, features=ALL) -> list[str]:
    """The launch's switches once gpu.resolve picked SwiftShader (no GPU here)."""
    return emulation.native_flags(env.model_copy(update={"webgl": "swiftshader"}), frozenset(features))


def test_sa2_limits_above_stock_swiftshader_are_applied_with_its_raised_limits():
    r, rows = plan(pixel(), host(no_gpu(), ALL))
    for name, value in (("MAX_CUBE_MAP_TEXTURE_SIZE", 32768), ("MAX_RENDERBUFFER_SIZE", 32768),
                        ("MAX_3D_TEXTURE_SIZE", 16384), ("MAX_ARRAY_TEXTURE_LAYERS", 4096),
                        ("MAX_VERTEX_UNIFORM_BLOCKS", 16), ("MAX_FRAGMENT_UNIFORM_BLOCKS", 16)):  # fmt: skip
        row = rows[f"gpu.webgl.limits.{name}"]
        assert row.plan == "APPLY" and row.accuracy == "bit_exact" and "raised limits (patch 0023)" in row.reason, row
        assert r.env.webgl_caps.limits[name] == value
    assert "raised" not in rows["gpu.webgl.limits.MAX_TEXTURE_SIZE"].reason  # 8192: SwiftShader's own
    # what stays above it (a build without patch 0025's 2, 8 and 16 samples: tests/unit/test_swiftshader_ext.py)
    for name, why in (("MAX_VIEWPORT_DIMS", "at most 16384"), ("MAX_SAMPLES", "patches 0023 and 0025")):
        row = rows[f"gpu.webgl.limits.{name}"]
        assert row.plan == "UNSUPPORTED" and why in row.reason and name not in r.env.webgl_caps.limits, row
    assert gpu.raises_limits(r.env.webgl_caps)
    assert "--lds-swiftshader=limits,fp16" in flags(r.env)
    assert not any(f.startswith("--lds-swiftshader") for f in flags(r.env, ANGLE))  # a build without 0023/0024
    # patch 0023's swiftshader_viewport: the Pixel 9a's 65536 reported, drawn at most 16384 wide
    r2, rows2 = plan(pixel(), host(no_gpu(), [*ALL, "swiftshader_viewport"]))
    row = rows2["gpu.webgl.limits.MAX_VIEWPORT_DIMS"]
    assert row.plan == "APPLY" and "draws at most 16384" in row.reason, row
    assert r2.env.webgl_caps.limits["MAX_VIEWPORT_DIMS"] == 65536

    # limits at or below stock SwiftShader's: its own limits, no switch
    low = BrowserEnvironmentConfig(webgl_caps={"limits": {"MAX_TEXTURE_SIZE": 4096, "MAX_ELEMENT_INDEX": 2**24}})
    assert not gpu.raises_limits(low.webgl_caps) and flags(low) == [f for f in flags(low) if "swiftshader" not in f]
    # the masked software bucket reports Intel's 16384: real on SwiftShader with the raised limits
    assert gpu.raises_limits(gpu.bucket_caps(gpu.table()["software"]))


def test_sa3_mobile_class_rounds_to_binary16_and_desktop_class_is_highp():
    r, rows = plan(pixel(**{"gpu:webgl.computed_precision": "DROP"}), host(no_gpu(), ALL))
    row = rows["gpu.webgl.computed_precision"]
    assert r.env.shader_precision == "fp16" and row.requested == computed_bits("fp16"), row
    assert row.plan == "APPLY" and row.mechanism == "EMULATED (LDS patch)" and row.accuracy == "class", row
    assert "not captured" in row.reason  # the class from the report until a recapture with collector 1.3.0
    assert rows["gpu.webgl.precision"].plan == "APPLY" and r.env.webgl_caps.precision == PIXEL_PRECISION

    r, rows = plan(pixel(**{"gpu:webgl.precision": APPLE, "gpu:webgl.computed_precision": HIGHP}), host(no_gpu(), ALL))
    assert r.env.shader_precision == "highp" and "gpu.webgl.precision.above_host" not in rows
    assert r.env.webgl_caps.precision == APPLE  # mediump/lowp as highp: SwiftShader now reports them so
    row = rows["gpu.webgl.computed_precision"]
    assert row.requested == computed_bits("highp") and row.mechanism == "NATIVE (LDS patch)", row
    assert "--disable-angle-features=enablePrecisionQualifiers" in flags(r.env)
    assert not any(f.startswith("--lds-swiftshader=") and "fp16" in f for f in flags(r.env))


def test_sa3_the_measurement_decides_the_class_and_the_session_is_checked_against_it():
    measured = with_obs(pixel(), **{"gpu:webgl.computed_precision": computed_bits("fp16")})
    r, rows = plan(measured, host(no_gpu(), ALL))
    row = rows["gpu.webgl.computed_precision"]
    assert row.source == row.requested == computed_bits("fp16") and "measured" not in row.reason
    # a GPU that reports binary16 but computes in fp32 (stock SwiftShader's own trait) is a highp class
    assert precision_class(computed_bits("highp"), PIXEL_PRECISION) == "highp"
    assert precision_class(None, PIXEL_PRECISION) == "fp16" and precision_class(None, None) is None
    # the session's capture page measures the same probe: applied when equal, a mismatch otherwise
    seen = with_obs(measured, **{"gpu:webgl.computed_precision": computed_bits("fp16")})
    out = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl.computed_precision"]["result"] == "APPLIED"
    fp32 = with_obs(measured, **{"gpu:webgl.computed_precision": computed_bits("highp")})
    out = {x["parameter"]: x for x in build_report(r.rows, fp32, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["gpu.webgl.computed_precision"]["result"] == "MISMATCH"


def test_a_measurement_beyond_the_class_is_not_claimed_as_applied():
    """An Apple GPU computes 32 bits; SwiftShader computes the highp class's 23, said UNSUPPORTED, the class
    still applied."""
    apple = {k: 32 for k in computed_bits("highp")}
    r, rows = plan(pixel(**{"gpu:webgl.precision": APPLE, "gpu:webgl.computed_precision": apple}), host(no_gpu(), ALL))
    row = rows["gpu.webgl.computed_precision"]
    assert (row.plan, row.requested, r.env.shader_precision) == ("UNSUPPORTED", computed_bits("highp"), "highp")
    assert "cannot show" in row.reason


def test_sa3_without_the_feature_or_on_a_gpu_host_nothing_is_claimed():
    r, rows = plan(pixel(), host(no_gpu(), ANGLE))
    row = rows["gpu.webgl.computed_precision"]
    assert row.plan == "UNSUPPORTED" and "patch 0024" in row.reason and r.env.shader_precision is None
    # a GPU host with all of a phone's limits (reporting highp: it computes mediump in fp32): another platform's,
    # so SwiftShader shows the phone's class (two modes; a phone whose other values SwiftShader has)
    phone = pixel(**{"gpu:webgl.limits": {**PIXEL_LIMITS, "MAX_VIEWPORT_DIMS": [16384, 16384]},
                     "gpu:webgl2.limits": {**PIXEL_LIMITS2, "MAX_VIEWPORT_DIMS": [16384, 16384], "MAX_SAMPLES": 4},
                     "gpu:webgl2.samples": {"RGBA8": [4]}})  # fmt: skip
    gpu_host = {**gpu.swiftshader_caps(), "gpu.hardware": True, "webgl.limits": PIXEL_LIMITS,
                "webgl2.limits": PIXEL_LIMITS2, "webgl.precision": APPLE}  # fmt: skip
    gpu_host["webgl.extensions"] = phone.value("gpu", "webgl.extensions")
    gpu_host["webgl2.extensions"] = phone.value("gpu", "webgl2.extensions")
    r, rows = plan(phone, host(gpu_host, ALL))
    why = rows["gpu.backend"].reason
    assert r.env.webgl == "auto" and "GPU is no android device's" in why, why  # the launch decides it the same
    r, rows = plan(pixel(), host(gpu_host, ALL), configuration_settings={"webgl": {"backend": "gpu"}})
    row = rows["gpu.webgl.computed_precision"]
    assert row.plan == "UNSUPPORTED" and "its own precision (highp)" in row.reason, row


def test_sb8_the_gpu_canvas_row_is_plausible_and_compared_with_the_device():
    """SB8's GPU canvas (SwiftShader at a phone's binary16 precision) only with the raster left to this host: with
    the device's raster class the 2D canvas is drawn on the CPU in that class and compared as such."""
    doc = with_obs(pixel(), **{"render:canvas_geometry": "device-hash"})
    r, rows = plan(doc, host(no_gpu(), ALL))
    assert rows["render.canvas_geometry"].plan == "INFO" and "drawn on the CPU" in COMPARED["render.canvas_geometry"][1]
    r, rows = plan(doc, host(no_gpu(), ALL), configuration_settings={"cpu": {"cpu_class": "host"}})
    row = rows["render.canvas_geometry"]
    assert row.plan == "APPLY" and row.reason == GPU_CANVAS and row.accuracy == "plausible", row
    assert row.mechanism == "EMULATED (LDS patch)"
    report = {x["parameter"]: x for x in build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)["rows"]}
    assert report["render.canvas_geometry"]["result"] == "APPLIED"  # equal by chance: said so
    other = with_obs(doc, **{"render:canvas_geometry": "session-hash"})
    report = {x["parameter"]: x for x in build_report(r.rows, other, r.env, "157.0.8103.78", None, None)["rows"]}
    got = report["render.canvas_geometry"]
    assert got["result"] == "INFO" and got["accuracy"] == "plausible" and "differs" in got["reason"], got
    # highp class (Apple): the canvas keeps being compared as the engine's own output
    r, rows = plan(
        with_obs(doc, **{"gpu:webgl.precision": APPLE, "gpu:webgl.computed_precision": HIGHP}), host(no_gpu(), ALL),
        configuration_settings={"cpu": {"cpu_class": "host"}},
    )
    assert rows["render.canvas_geometry"].plan == "INFO"


def test_validator_names_the_mechanism_for_template_profiles():
    no_gpu_host = {"gpu.hardware": False}
    feats = {"features": ALL}
    android = BrowserEnvironmentConfig(user_agent=ANDROID_UA, webgl="auto")
    assert (
        emulation.shader_precision(android) == "fp16" and emulation.shader_precision(BrowserEnvironmentConfig()) is None
    )
    rep = validate(android, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                                    build_patch=feats, gpu_baseline=no_gpu_host))  # fmt: skip
    assert rep.params["shader_precision"] == "EMULATED (LDS patch)"
    assert "shader_precision_fp16" in {i["code"] for i in rep.issues}
    auto = validate(android, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                                     build_patch=feats, gpu_baseline={"gpu.hardware": True}))  # fmt: skip
    assert auto.params["shader_precision"] == "EMULATED (LDS patch)"  # another OS: SwiftShader on a GPU host too
    chosen = android.model_copy(update={"webgl": "gpu"})
    on_gpu = validate(chosen, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                                      build_patch=feats, gpu_baseline={"gpu.hardware": True}))  # fmt: skip
    assert on_gpu.params["shader_precision"] == "UNSUPPORTED"
    assert "shader_precision_host_gpu" in {i["code"] for i in on_gpu.issues}
    old = validate(android, Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                                    build_patch={"features": ANGLE}, gpu_baseline=no_gpu_host))  # fmt: skip
    assert "shader_precision_unsupported" in {i["code"] for i in old.issues}
    desktop = validate(BrowserEnvironmentConfig(), Context(runtime="chromium", isolation="process",
                       build_version="157.0.8103.78", build_patch=feats, gpu_baseline=no_gpu_host))  # fmt: skip
    assert desktop.params["shader_precision"] == "NATIVE" and not any("shader_precision" in i["code"]
                                                                       for i in desktop.issues)  # fmt: skip
