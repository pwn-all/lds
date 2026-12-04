"""Collector 1.14.0's GPU per powerPreference in the plan, the launch and the report (patch 0126):
Chrome on Windows, Android and an Apple Silicon Mac answer every preference with one GPU, which the identity's strings
already are; a Mac with two GPUs (tests/fixtures/devicelab/two_gpus.json, synthetic) gets the other GPU's strings for
the preference that reaches it, in WebGL contexts and WebGPU adapters alike."""

import base64
import json
from pathlib import Path

from lds.devicelab.report import build_report
from tests.unit.test_swiftshader_class import flags, with_obs
from tests.unit.test_webgl_device_caps import host, no_gpu, plan
from tests.unit.test_webgpu_device import G5, pixel9a

TWO = json.loads((Path(__file__).resolve().parents[1] / "fixtures/devicelab/two_gpus.json").read_text())["observations"]
NATIVE = [*G5, "webgl_identity", "gpu_power_preference"]
DEVICE = {"webgl": {"identity": "device"}}
AMD = "ANGLE (AMD, ANGLE Metal Renderer: AMD Radeon Pro 5500M, Unspecified Version)"
INTEL = TWO["gpu:webgl.unmasked_renderer"]


def two_gpus(**values):
    return with_obs(pixel9a(), **{**TWO, **values})


def identity_switch(found):
    sw = next(f for f in found if f.startswith("--lds-webgl-identity="))
    return json.loads(base64.b64decode(sw.partition("=")[2]))


def test_a_mac_with_two_gpus_reports_each_preferences_gpu():
    r, rows = plan(two_gpus(), host(no_gpu(), NATIVE), configuration_settings=DEVICE)
    power = r.env.webgl_identity.model_dump(exclude_none=True)["power"]
    assert power == {"high-performance": {"unmasked_vendor": "Google Inc. (AMD)", "unmasked_renderer": AMD},
                     "low-power": {"webgpu": {"vendor": "intel", "architecture": "gen-9"}}}  # fmt: skip
    assert identity_switch(flags(r.env, NATIVE))["power"] == power
    gl, adapters = rows["gpu.webgl.power_preference"], rows["gpu.webgpu.adapters"]
    assert gl.plan == adapters.plan == "APPLY" and "patch 0126" in gl.reason
    assert gl.requested["high-performance"]["unmasked_renderer"] == AMD and gl.requested["default"]["unmasked_renderer"] == INTEL
    assert adapters.requested["low-power"]["vendor"] == "intel" and adapters.requested["default"]["vendor"] == "amd"
    assert "low-power differ" in adapters.reason  # its features are its own: the default adapter's are reported
    # a build without patch 0126 answers every preference alike: said, and the launch passes no "power"
    r, rows = plan(two_gpus(), host(no_gpu(), [*G5, "webgl_identity"]), configuration_settings=DEVICE)
    assert r.env.webgl_identity.power is None
    assert rows["gpu.webgl.power_preference"].plan == rows["gpu.webgpu.adapters"].plan == "UNSUPPORTED"
    assert "gpu_power_preference" in rows["gpu.webgpu.adapters"].reason
    r, _ = plan(two_gpus(), host(no_gpu(), NATIVE), configuration_settings=DEVICE)
    assert "power" not in identity_switch(flags(r.env, [*G5, "webgl_identity"]))


def test_one_gpu_for_every_preference_needs_nothing_new():
    """Chrome on Windows (crbug.com/369219127) and an Apple Silicon Mac: the default's strings everywhere, on any
    build; a capture of an earlier collector plans nothing; masked reports its bucket for every preference."""
    one = TWO["gpu:webgl.power_preference"]["webgl"]["default"]
    adapter = TWO["gpu:webgpu.adapters"]["default"]
    same = {"gpu:webgl.power_preference": {"webgl": {k: one for k in ("default", "low-power", "high-performance")}},
            "gpu:webgpu.adapters": {**{k: adapter for k in ("default", "low-power", "high-performance")},
                                    "fallback": None}}  # fmt: skip
    for features in (NATIVE, [*G5, "webgl_identity"]):
        r, rows = plan(two_gpus(**same), host(no_gpu(), features), configuration_settings=DEVICE)
        assert r.env.webgl_identity.power is None
        assert rows["gpu.webgl.power_preference"].plan == rows["gpu.webgpu.adapters"].plan == "APPLY"
        assert "crbug.com/369219127" in rows["gpu.webgpu.adapters"].reason
    _, rows = plan(pixel9a(), host(no_gpu(), NATIVE), configuration_settings=DEVICE)
    assert rows["gpu.webgl.power_preference"].plan == rows["gpu.webgpu.adapters"].plan == "NOT_REQUESTED"
    _, rows = plan(two_gpus(), host(no_gpu(), NATIVE), configuration_settings={"webgl": {"identity": "masked"}})
    assert rows["gpu.webgpu.adapters"].plan == "INFO" and "masked" in rows["gpu.webgpu.adapters"].reason


def test_the_report_compares_each_preferences_strings():
    r, _ = plan(two_gpus(), host(no_gpu(), NATIVE), configuration_settings=DEVICE)

    def report(session):
        rows = build_report(r.rows, session, r.env, "157.0.8103.78", None, None)["rows"]
        return {x["parameter"]: x for x in rows}

    out = report(two_gpus())
    assert out["gpu.webgl.power_preference"]["result"] == out["gpu.webgpu.adapters"]["result"] == "APPLIED"
    one = TWO["gpu:webgl.power_preference"]["webgl"]["default"]
    flat = {"webgl": {k: one for k in ("default", "low-power", "high-performance")}}
    out = report(two_gpus(**{"gpu:webgl.power_preference": flat}))  # the session gave its one GPU to every context
    assert out["gpu.webgl.power_preference"]["result"] == "MISMATCH"
    assert out["gpu.webgl.power_preference"]["observed"]["high-performance"]["unmasked_renderer"] == INTEL
