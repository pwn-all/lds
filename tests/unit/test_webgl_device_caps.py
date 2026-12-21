"""In the backend: the device's WebGL limits, precision and sample counts through one switch
(--lds-webgl-caps, patches 0005 and 0020), the backend choice of WebGL auto, the active-context limit (0021), the
hardware-decoding answer (0022) and the GPU process's cgroup quota: the plan rows, what reaches the launch and the
report's check against a session's capture. The effect in the browser: tests/integration/test_native_webgl_device.py."""

import base64
import json
from pathlib import Path

from lds.devicelab.report import GPU_THROTTLE, build_report, throttle_row
from lds.devicelab.resolve import HostInfo, resolve, shortfall
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.platform.linux import cgroup
from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import SAMPLE_FORMATS, BrowserEnvironmentConfig, WebGLCaps

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
ANGLE = ["webgl_caps", "webgl_caps_angle", "webgl_max_contexts", "media_hw", "user_agent", "platform"]
SOFT = gpu.swiftshader_caps()
# Pixel 9a (Chrome on Android, ANGLE Vulkan on a Mali-G715), as a capture shows it; samples and the context
# limit are synthetic until a recapture with collector 1.2.0
PIXEL_LIMITS = {
    "MAX_TEXTURE_SIZE": 8192, "MAX_CUBE_MAP_TEXTURE_SIZE": 32768, "MAX_RENDERBUFFER_SIZE": 32768,
    "MAX_VIEWPORT_DIMS": [65536, 65536], "MAX_VERTEX_ATTRIBS": 16, "MAX_VERTEX_UNIFORM_VECTORS": 4096,
    "MAX_VARYING_VECTORS": 30, "MAX_FRAGMENT_UNIFORM_VECTORS": 4096, "MAX_COMBINED_TEXTURE_IMAGE_UNITS": 64,
    "MAX_TEXTURE_IMAGE_UNITS": 32, "MAX_VERTEX_TEXTURE_IMAGE_UNITS": 32, "MAX_DRAW_BUFFERS": 7,
    "MAX_COLOR_ATTACHMENTS": 7,
}  # fmt: skip
PIXEL_LIMITS2 = {
    **PIXEL_LIMITS, "MAX_3D_TEXTURE_SIZE": 16384, "MAX_ARRAY_TEXTURE_LAYERS": 4096, "MAX_SAMPLES": 16,
    "MAX_ELEMENTS_VERTICES": 2147483647, "MAX_ELEMENTS_INDICES": 2147483647, "MAX_ELEMENT_INDEX": 1073741823,
    "MAX_UNIFORM_BUFFER_BINDINGS": 72, "MAX_UNIFORM_BLOCK_SIZE": 65536, "MAX_VERTEX_UNIFORM_COMPONENTS": 16384,
    "MAX_VERTEX_UNIFORM_BLOCKS": 16, "MAX_VERTEX_OUTPUT_COMPONENTS": 124, "MAX_FRAGMENT_UNIFORM_COMPONENTS": 16384,
    "MAX_FRAGMENT_UNIFORM_BLOCKS": 16, "MAX_FRAGMENT_INPUT_COMPONENTS": 128, "MAX_COMBINED_UNIFORM_BLOCKS": 60,
    "MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS": 2147483647, "MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS": 2147483647,
    "MAX_VARYING_COMPONENTS": 120, "MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS": 128,
    "MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS": 4, "MAX_TRANSFORM_FEEDBACK_SEPARATE_COMPONENTS": 4,
    "MAX_PROGRAM_TEXEL_OFFSET": 7, "MIN_PROGRAM_TEXEL_OFFSET": -8,
}  # fmt: skip
PIXEL_PRECISION = {
    f"{s}.{p}": v
    for s in ("VERTEX_SHADER", "FRAGMENT_SHADER")
    for p, v in (("LOW_FLOAT", [15, 15, 10]), ("MEDIUM_FLOAT", [15, 15, 10]), ("HIGH_FLOAT", [127, 127, 23]),
                 ("LOW_INT", [15, 14, 0]), ("MEDIUM_INT", [15, 14, 0]), ("HIGH_INT", [31, 30, 0]))
}  # fmt: skip
PIXEL_SAMPLES = {"RGBA8": [16, 8, 4], "DEPTH24_STENCIL8": [4], "RGBA16F": [], "RGBA32F": [4]}


def pixel(**values) -> DeviceSnapshotDoc:
    """The android fixture with the Pixel 9a's WebGL values (`values`: (category, name) -> value overrides)."""
    d = json.loads((FIXTURES / "android_chrome.json").read_text())
    want = {("gpu", "webgl.limits"): PIXEL_LIMITS, ("gpu", "webgl2.limits"): PIXEL_LIMITS2,
            ("gpu", "webgl.precision"): PIXEL_PRECISION, ("gpu", "webgl2.samples"): PIXEL_SAMPLES,
            **{tuple(k.split(":")): v for k, v in values.items()}}  # fmt: skip
    for o in d["observations"]:
        if (o["category"], o["name"]) in want:
            o["value"] = want.pop((o["category"], o["name"]))
    d["observations"] = [o for o in d["observations"] if o["value"] != "DROP"]
    return DeviceSnapshotDoc.model_validate(d)


def host(baseline=None, features=ANGLE, cpu_quota=False) -> HostInfo:
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": list(features)}
    h = HostInfo("linux", build, True, {"DejaVu Sans"}, baseline)
    h.cpu_quota = cpu_quota
    return h


def no_gpu() -> dict:
    """This host as the Chromium lane sees it: no GPU, SwiftShader's values verified by Device Lab."""
    return {**SOFT, "gpu.hardware": False}


def plan(doc, h, **settings):
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1", **settings), {"s1": doc}, h)
    return r, {x.parameter: x for x in r.rows}


def caps_switch(env: BrowserEnvironmentConfig, features=ANGLE) -> dict:
    flags = emulation.native_flags(env, frozenset(features))
    sw = next(f for f in flags if f.startswith("--lds-webgl-caps="))
    return json.loads(base64.b64decode(sw.partition("=")[2]))


def test_a_devices_eight_draw_buffers_reach_the_swiftshader_launch():
    """The plan and the WebGL caps switch both carry the captured limits."""
    doc = DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "capture-host.json").read_text()))
    features = [*ANGLE, "swiftshader_limits", "webgl_caps_pls_reported"]
    r, rows = plan(doc, host(no_gpu(), features=features))
    limits = caps_switch(r.env, features)["limits"]
    for name in ("MAX_DRAW_BUFFERS", "MAX_COLOR_ATTACHMENTS"):
        row = rows[f"gpu.webgl.limits.{name}"]
        assert (row.plan, row.requested) == ("APPLY", 8), row
        assert r.env.webgl_caps.limits[name] == limits[name] == 8


def test_sa1_every_limit_precision_and_sample_count_the_host_can_lower_to():
    r, rows = plan(pixel(), host(no_gpu()))
    caps = r.env.webgl_caps
    # lowered or equal: applied (ANGLE enforces them; equal ones are checked all the same)
    for name in (
        "MAX_TEXTURE_SIZE",
        "MAX_VARYING_VECTORS",
        "MAX_DRAW_BUFFERS",
        "MAX_VERTEX_UNIFORM_VECTORS",
        "MAX_UNIFORM_BLOCK_SIZE",
        "MIN_PROGRAM_TEXEL_OFFSET",
        "MAX_COLOR_ATTACHMENTS",
    ):
        row = rows[f"gpu.webgl.limits.{name}"]
        assert row.plan == "APPLY" and row.mechanism == "NATIVE (LDS patch)" and row.accuracy == "bit_exact", row
        assert caps.limits[name] == min(PIXEL_LIMITS2[name], PIXEL_LIMITS.get(name, 1 << 40))
    # reported aggregates take the device's value, above the host's (245760) too
    combined = rows["gpu.webgl.limits.MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS"]
    assert combined.plan == "APPLY" and caps.limits["MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS"] == 2147483647
    assert "reported only" in combined.reason
    # above SwiftShader: LDS does not raise; the reason names what would
    for name, item in (("MAX_VIEWPORT_DIMS", "lowers capabilities only"), ("MAX_CUBE_MAP_TEXTURE_SIZE", "lowers capabilities only"),
                       ("MAX_SAMPLES", "patches 0023 and 0025")):  # fmt: skip
        row = rows[f"gpu.webgl.limits.{name}"]
        assert row.plan == "UNSUPPORTED" and item in row.reason and row.accuracy is None and name not in caps.limits
    # precision: the Pixel's fp16 mediump/lowp equals SwiftShader's report; all twelve applied
    assert rows["gpu.webgl.precision"].plan == "APPLY" and caps.precision == PIXEL_PRECISION
    # sample counts: RGBA8's 16 and 8 are above SwiftShader's [4]; the float formats lower
    assert caps.samples == {"DEPTH24_STENCIL8": [4], "RGBA16F": [], "RGBA32F": [4]}
    above = rows["gpu.webgl2.samples.above_host"]
    assert above.plan == "UNSUPPORTED" and above.source == {"RGBA8": [16, 8, 4]} and "0025" in above.reason
    # one switch: Blink's allow-lists and ANGLE's limits, precision and samples (by GL enum)
    doc = caps_switch(r.env)
    assert set(doc) == {"webgl2", "ext1", "ext2", "limits", "precision", "samples"}
    assert doc["samples"] == {str(SAMPLE_FORMATS["RGBA16F"]): [], str(0x88F0): [4], str(0x8814): [4]}
    assert doc["limits"]["MAX_ELEMENT_INDEX"] == 1073741823


def test_a_devices_sample_count_1_needs_the_build_that_lists_it():
    """Direct3D 11 lists sample count 1, ANGLE on Vulkan (SwiftShader) never; patch 0020 with
    webgl_caps_samples_one lists the device's 1 where the format multisamples, so only then it is applied."""
    d3d = pixel(**{"gpu:webgl2.samples": {"RGBA8": [4, 1]}})
    _, rows = plan(d3d, host(no_gpu()))
    assert rows["gpu.webgl2.samples.above_host"].source == {"RGBA8": [4, 1]}
    r, rows = plan(d3d, host(no_gpu(), features=[*ANGLE, "webgl_caps_samples_one"]))
    assert "gpu.webgl2.samples.above_host" not in rows and r.env.webgl_caps.samples == {"RGBA8": [4, 1]}


def test_sa1_apple_precision_needs_sa3_and_a_build_without_0020_lowers_sizes_only():
    apple = {k: [127, 127, 23] if k.endswith("FLOAT") else [31, 30, 0] for k in PIXEL_PRECISION}
    r, rows = plan(pixel(**{"gpu:webgl.precision": apple}), host(no_gpu()))
    high = rows["gpu.webgl.precision.above_host"]  # SwiftShader reports mediump as fp16: highp needs SA3
    assert high.plan == "UNSUPPORTED" and "lowers capabilities only" in high.reason and "VERTEX_SHADER.MEDIUM_FLOAT" in high.source
    assert set(r.env.webgl_caps.precision) == {k for k in apple if ".HIGH_" in k}  # only highp equals SwiftShader's

    old = [f for f in ANGLE if f != "webgl_caps_angle"]
    r, rows = plan(pixel(), host(no_gpu(), features=old))
    assert set(r.env.webgl_caps.limits) == {"MAX_TEXTURE_SIZE"}  # the other sizes of the Pixel are above SwiftShader
    for p in ("gpu.webgl.limits.MAX_VERTEX_ATTRIBS", "gpu.webgl.precision", "gpu.webgl2.samples"):
        assert rows[p].plan == "UNSUPPORTED" and "0020" in rows[p].reason, rows[p]
    assert "precision" not in caps_switch(r.env, old) and not r.env.webgl_caps.precision


def test_sa1_the_env_model_refuses_what_no_conforming_implementation_reports():
    for bad in ({"limits": {"MAX_VERTEX_ATTRIBS": 8}},  # WebGL2's minimum is 16
                {"limits": {"MIN_PROGRAM_TEXEL_OFFSET": -7}},
                {"limits": {"ALIASED_LINE_WIDTH_RANGE": 0}},  # a range's maximum: at least 1 (0020 lowers it)
                {"limits": {"MAX_CLIP_DISTANCES_WEBGL": 4}},  # WEBGL_clip_cull_distance's minimum is 8
                {"limits": {"MAX_LINE_WIDTH": 1}},  # no limit LDS sets
                {"precision": {"VERTEX_SHADER.HIGH_INT": [16, 16, 0]}},  # ES 2.0's, below ES 3.0's
                {"precision": {"GEOMETRY_SHADER.HIGH_INT": [31, 30, 0]}},
                {"samples": {"RGBA8": [3]}}, {"samples": {"RGB9_E5": [4]}}):  # fmt: skip
        try:
            WebGLCaps.model_validate(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    ok = WebGLCaps(webgl2=False, limits={"MAX_VERTEX_ATTRIBS": 8}, precision={"VERTEX_SHADER.HIGH_INT": [16, 16, 0]})
    assert ok.limits == {"MAX_VERTEX_ATTRIBS": 8}  # WebGL1 only: ES 2.0's minimums


def test_sa7_webgl_auto_is_the_launchs_two_modes():
    """WebGL auto (two modes, the launch's rule): SwiftShader without a GPU in the launch context and
    for another platform's profile on any GPU; this host's GPU for a profile of its own platform, whatever it lacks
    (the device's values it cannot show say so in their own rows)."""
    pix = pixel()
    # no GPU here: SwiftShader, as before
    _, rows = plan(pix, host(no_gpu()))
    assert (rows["gpu.backend"].plan, rows["gpu.backend"].requested) == ("APPLY", "swiftshader")
    big = {k: v for k, v in SOFT.items()}
    big["webgl2.limits"] = {**SOFT["webgl2.limits"], **{k: v for k, v in PIXEL_LIMITS2.items() if isinstance(v, int)},
                            "MAX_VIEWPORT_DIMS": [65536, 65536]}  # fmt: skip
    big["webgl.limits"] = {**SOFT["webgl.limits"], **PIXEL_LIMITS}
    big["webgl2.samples"] = {f: [16, 8, 4] for f in SAMPLE_FORMATS}
    big["webgl.extensions"] = sorted({*SOFT["webgl.extensions"], *pix.value("gpu", "webgl.extensions")})
    big["webgl2.extensions"] = sorted({*SOFT["webgl2.extensions"], *pix.value("gpu", "webgl2.extensions")})
    assert shortfall({k: pix.value("gpu", k) for k in big}, big) == []
    # an Android profile on this Linux host's GPU, even one that has everything: SwiftShader as the phone's class,
    # its restrictions planned against SwiftShader's values (WEBGL_debug_shaders: without patch 0026 in these
    # features its translator output would be SwiftShader's, so it is hidden)
    r, rows = plan(pix, host({**big, "gpu.hardware": True}))
    assert (rows["gpu.backend"].requested, r.env.webgl) == ("swiftshader", "auto")  # the launch decides it the same
    assert "linux host's GPU is no android device's" in rows["gpu.backend"].reason
    want = set(pix.value("gpu", "webgl.extensions")) & set(SOFT["webgl.extensions"]) - {"WEBGL_debug_shaders"}
    assert r.env.webgl_caps.ext1 == sorted(want)
    # a Windows device on a Windows host's GPU: kept, the launch decides auto as Device Lab did
    win = DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "windows_chrome_nvidia.json").read_text()))
    own = host({**big, "gpu.hardware": True})
    own.host_os = "windows"
    r, rows = plan(win, own)
    assert (rows["gpu.backend"].requested, r.env.webgl) == ("gpu", "auto")
    assert "as a windows device's" in rows["gpu.backend"].reason and rows["gpu.backend"].accuracy == "class"
    # one without the device's samples and extensions: still this GPU; what it lacks is named and has its rows
    weak = {**big, "webgl2.samples": {f: [] for f in SAMPLE_FORMATS}, "webgl2.limits": {**big["webgl2.limits"],
            "MAX_SAMPLES": 0}, "webgl.extensions": ["ANGLE_instanced_arrays"], "webgl2.extensions": []}  # fmt: skip
    own.webgl_host = {**weak, "gpu.hardware": True}
    r, rows = plan(win, own)
    assert (rows["gpu.backend"].requested, r.env.webgl) == ("gpu", "auto")
    assert "it lacks " in rows["gpu.backend"].reason
    assert rows["gpu.webgl.extensions.missing_on_host"].plan == "UNSUPPORTED"
    # not verified (no GPU probe page): this GPU all the same, said so
    own.webgl_host = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (NVIDIA ...)"}
    r, rows = plan(win, own)
    assert (rows["gpu.backend"].requested, r.env.webgl) == ("gpu", "auto")
    assert "not verified" in rows["gpu.backend"].reason
    # the profile forces one: no choice
    r, rows = plan(pix, host({**weak, "gpu.hardware": True}), configuration_settings={"webgl": {"backend": "gpu"}})
    assert r.env.webgl == "gpu" and rows["gpu.backend"].requested == "gpu"


def test_sa10_context_limit_and_hardware_decoding():
    r, rows = plan(pixel(), host(no_gpu()))
    assert r.env.webgl_max_contexts == 8 and rows["gpu.webgl.max_contexts"].accuracy == "bit_exact"
    # the fixture: h264, vp8, vp9 and hevc in hardware, av1 not; this build decodes all but hevc itself
    assert r.env.media_hw == ["h264", "vp8", "vp9"]
    dec = rows["capabilities.media_decoding"]
    assert dec.plan == "APPLY" and dec.mechanism == "EMULATED (LDS patch)" and dec.accuracy == "class"
    assert dec.requested == {
        'video/mp4; codecs="avc1.640028"': True,
        'video/webm; codecs="vp8"': True,
        'video/webm; codecs="vp09.00.10.08"': True,
        'video/mp4; codecs="av01.0.05M.08"': False,
    }
    assert rows["capabilities.media_decoding.other"].plan == "UNSUPPORTED"  # HEVC: no decoder in this build
    flags = emulation.native_flags(r.env, frozenset(ANGLE))
    assert "--lds-webgl-max-contexts=8" in flags and "--lds-media-hw=h264,vp8,vp9" in flags
    # a capture before collector 1.2.0: Chrome on Android's own 8, a compile-time constant
    r, rows = plan(pixel(**{"gpu:webgl.max_contexts": "DROP", "capabilities:media_decoding": "DROP"}), host(no_gpu()))
    assert r.env.webgl_max_contexts == 8 and "capture it again" in rows["gpu.webgl.max_contexts"].reason
    assert r.env.media_hw is None and rows["capabilities.media_decoding"].plan == "NOT_REQUESTED"
    # a build without the patches: never claimed
    r, rows = plan(pixel(), host(no_gpu(), features=["webgl_caps"]))
    assert rows["gpu.webgl.max_contexts"].plan == "UNSUPPORTED" and r.env.webgl_max_contexts is None
    assert rows["capabilities.media_decoding"].plan == "UNSUPPORTED" and r.env.media_hw is None


def test_sample_counts_above_max_samples_are_not_applied():
    """Chrome 149 listed 16 and 8 with MAX_SAMPLES 4; patch 0020 lists none above MAX_SAMPLES."""
    limits = {**PIXEL_LIMITS2, "MAX_SAMPLES": 4}
    doc = pixel(**{"gpu:webgl2.limits": limits, "gpu:webgl.limits": {**PIXEL_LIMITS},
                   "gpu:webgl2.samples": {"RGBA8": [16, 8, 4], "RGBA16F": [4]}})  # fmt: skip
    host_has = no_gpu()
    host_has["webgl2.samples"] = {**host_has.get("webgl2.samples", {}), "RGBA8": [16, 8, 4], "RGBA16F": [4]}
    host_has["webgl2.limits"] = {**host_has.get("webgl2.limits", {}), "MAX_SAMPLES": 16}
    r, rows = plan(doc, host(host_has))
    assert rows["gpu.webgl.limits.MAX_SAMPLES"].requested == 4
    above = rows["gpu.webgl2.samples.above_host"]
    assert above.plan == "UNSUPPORTED" and above.source == {"RGBA8": [16, 8, 4]} and "MAX_SAMPLES" in above.reason
    assert r.env is not None and r.env.webgl_caps.samples == {"RGBA16F": [4]}


def test_the_report_checks_each_row_against_the_session():
    r, _ = plan(pixel(), host(no_gpu()))
    same = pixel(**{"gpu:webgl2.samples": {**PIXEL_SAMPLES, "RGBA8": [4]}})  # what the session can show
    rep = {x["parameter"]: x for x in build_report(r.rows, same, r.env, "157.0.8103.78", None, None)["rows"]}
    for p in (
        "gpu.webgl.precision",
        "gpu.webgl2.samples",
        "gpu.webgl.max_contexts",
        "capabilities.media_decoding",
        "gpu.webgl.limits.MAX_DRAW_BUFFERS",
        "gpu.webgl.limits.MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS",
    ):
        assert rep[p]["result"] == "APPLIED", rep[p]
    host_seen = DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "capture-host.json").read_text()))
    rep = {x["parameter"]: x for x in build_report(r.rows, host_seen, r.env, "157.0.8103.78", None, None)["rows"]}
    for p in ("gpu.webgl2.samples", "gpu.webgl.max_contexts", "capabilities.media_decoding"):
        assert rep[p]["result"] == "MISMATCH", rep[p]


def test_sa10_gpu_speed_rows_and_report():
    perf = {"mode": "relative", "categories": ["cpu", "gpu"]}
    _, rows = plan(pixel(), host(no_gpu()), enabled_adapters={"performance": True}, performance_settings=perf)
    assert rows[GPU_THROTTLE].plan == "UNSUPPORTED" and "Delegate=yes" in rows[GPU_THROTTLE].reason
    r, rows = plan(pixel(), host(no_gpu(), cpu_quota=True), enabled_adapters={"performance": True},
                   performance_settings=perf)  # fmt: skip
    row = rows[GPU_THROTTLE]
    assert (row.plan, row.requested, r.env.gpu_throttling_rate) == ("APPLY", 1.0, 1.0)  # the session calibrates
    assert set(row.source) == {"gpu.webgl_fill", "gpu.webgl_geometry", "gpu.webgl_texture"}
    goal = {"gpu.webgl_fill": 30.0, "gpu.webgl_geometry": 60.0}
    seen = {"mode": "relative", "rate": 3.0, "tolerance": 0.25, "base": {"gpu.webgl_fill": 10.0},
            "measured": {"gpu.webgl_fill": 33.0, "gpu.webgl_geometry": 57.0}, "target": goal, "calibration": {}}  # fmt: skip
    out = throttle_row(row, seen)
    assert out.result == "WITHIN_TOLERANCE" and out.observed["rate"] == 3.0
    assert throttle_row(row, {**seen, "measured": {"gpu.webgl_fill": 10.0, "gpu.webgl_geometry": 20.0}}).result == (
        "OUT_OF_TOLERANCE"
    )
    rep = build_report([row], pixel(), r.env, "157", None, None, gpu_perf=seen)["rows"]
    assert rep[0]["result"] == "WITHIN_TOLERANCE"
    assert build_report([row], pixel(), r.env, "157", None, None)["rows"][0]["result"] == "MISMATCH"  # not measured


def test_gpu_cgroup_share(tmp_path):
    cg = tmp_path / "lds-gpu-x"
    cg.mkdir()
    cgroup.set_share(cg, 4, cpus=8)
    assert (cg / "cpu.max").read_text() == f"{2 * cgroup.PERIOD} {cgroup.PERIOD}"  # 2 of 8 CPUs
    cgroup.set_share(cg, 1, cpus=8)
    assert (cg / "cpu.max").read_text() == f"max {cgroup.PERIOD}"
    cgroup.set_share(cg, 20, cpus=1)
    assert (cg / "cpu.max").read_text() == f"1000 {cgroup.PERIOD}"  # the kernel's 1 ms minimum


def test_the_gpu_row_is_a_throttle_row():
    row = ExpectedRow(adapter="performance", parameter=GPU_THROTTLE, requested=1.0, plan="UNSUPPORTED")
    assert throttle_row(row, None).result == "UNSUPPORTED"


def test_max_varying_components_must_match_four_times_vectors():
    """ANGLE reports GL_MAX_VARYING_COMPONENTS as 4 * maxVaryingVectors (Context.cpp), never caps.maxVaryingComponents:
    a captured value that differs (such as a farbled 119 for 30 vectors) must be UNSUPPORTED rather than MISMATCH."""
    r_ok, rows_ok = plan(pixel(), host(no_gpu()))
    assert rows_ok["gpu.webgl.limits.MAX_VARYING_COMPONENTS"].plan == "APPLY"
    assert r_ok.env.webgl_caps.limits["MAX_VARYING_COMPONENTS"] == 120

    farbled = pixel(**{"gpu:webgl2.limits": {**PIXEL_LIMITS2, "MAX_VARYING_COMPONENTS": 119}})
    r_bad, rows_bad = plan(farbled, host(no_gpu()))
    row = rows_bad["gpu.webgl.limits.MAX_VARYING_COMPONENTS"]
    assert row.plan == "UNSUPPORTED"
    assert "4 * MAX_VARYING_VECTORS (120 for 30 vectors), not 119" in row.reason
    assert "MAX_VARYING_COMPONENTS" not in r_bad.env.webgl_caps.limits
    assert rows_bad["gpu.webgl.limits.MAX_VARYING_VECTORS"].plan == "APPLY"
