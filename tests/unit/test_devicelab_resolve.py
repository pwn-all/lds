import json
from pathlib import Path

from lds.devicelab.resolve import HostInfo, merge_limits, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.devicelab.validator import validate_profile
from lds.schemas.environment import SIZE_LIMITS, resolve_for_build

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
STOCK = ["user_agent", "client_hints", "ch_build_grease", "platform", "hardware_concurrency", "device_memory",
         "color_depth", "timezone", "screen", "viewport"]


def doc(name, changes=None):
    d = json.loads((FIXTURES / f"{name}.json").read_text())
    for (cat, obs_name), value in (changes or {}).items():
        next(o for o in d["observations"] if o["category"] == cat and o["name"] == obs_name)["value"] = value
    return DeviceSnapshotDoc.model_validate(d)


def host(patched=False, fonts=("DejaVu Sans",), webgl_host=None, os_name="linux", pulse=True, features=STOCK):
    feats = features + (["webgl_caps"] if patched else [])
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": feats}
    # the fonts are the library's too: a device of another OS takes the library's alone (FontSet.library_only)
    return HostInfo(os_name, build, pulse, set(fonts), webgl_host, library_families=set(fonts))


def profile(**kw):  # GPU identity host unless asked: auto is test_backend_review_fixes'
    cfg = dict(kw.pop("configuration_settings", None) or {})
    cfg["webgl"] = {"identity": "host", **cfg.get("webgl", {})}
    return LabProfileCreate(name="p", source_snapshot_id="s1", configuration_settings=cfg, **kw)


# the device's GPU strings: identity host is this host's own values, which a profile of another platform than this
# host's may not take; the build needs webgl_identity for them
DEVICE_GPU = {"webgl": {"identity": "device"}}
GPU_STRINGS = [*STOCK, "webgl_identity"]


def rows(r, adapter=None):
    return {x.parameter: x for x in r.rows if adapter is None or x.adapter == adapter}


def test_chrome_snapshot_gives_an_env_with_version_placeholders():
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host())
    env = r.env
    assert env is not None and not r.composite and set(r.sources.values()) == {"s1"}
    assert env.user_agent.endswith("Chrome/{major}.0.0.0 Safari/537.36") and "Windows NT 10.0" in env.user_agent
    ch = env.client_hints
    assert (ch.platform, ch.platform_version, ch.architecture, ch.bitness) == ("Windows", "15.0.0", "x86", "64")
    assert ch.brands is None and ch.full_version_list is None  # the build's own, with its GREASE entry
    assert rows(r)["client_hints"].mechanism == "NATIVE (LDS patch)" and "own" in rows(r)["client_hints"].reason
    assert (env.platform, env.hardware_concurrency, env.device_memory) == ("Win32", 16, 8)
    assert (env.languages, env.timezone, env.screen.width, env.viewport.height) == (
        ["en-US", "en", "de"],
        None,  # the session's exit decides, not the capture
        1920,
        945,
    )
    assert env.audio_output.sample_rate == 48000 and env.audio_output.channels == 2
    assert "Chrome/157.0.0.0" in resolve_for_build(env, "157.0.8103.78").user_agent
    ua = rows(r)["platform.user_agent"]
    assert ua.plan == "APPLY" and ua.mechanism == "NATIVE (LDS patch)" and "{major}" in ua.requested
    assert rows(r)["display.refresh_rate_hz"].plan == "UNSUPPORTED"  # a build without max_fps: never claimed


def test_without_ch_build_grease_a_chrome_snapshot_gets_no_client_hints():
    # LDS has no brand list of its own: an older patch 0001 would send an empty one, so nothing is passed
    older = host(features=[f for f in STOCK if f != "ch_build_grease"])
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, older)
    ch = rows(r)["client_hints"]
    assert ch.plan == "UNSUPPORTED" and "ch_build_grease" in ch.reason and r.env.client_hints is None
    assert rows(r)["platform.user_agent"].plan == "APPLY"


def test_safari_identity_applies_the_string_but_not_the_engine():
    r = resolve(profile(), {"s1": doc("macos_safari_m1")}, host())
    ua = rows(r)["platform.user_agent"]
    assert ua.plan == "APPLY" and "Version/17.1 Safari" in r.env.user_agent and "{major}" not in r.env.user_agent
    assert "engine stays Chromium" in ua.reason  # honest: only the string, not WebKit
    assert rows(r)["platform.navigator_platform"].plan == "APPLY" and r.env.platform == "MacIntel"
    assert rows(r)["platform.mobile"].plan == "APPLY" and r.env.mobile is False
    ch = rows(r)["client_hints"]  # Safari has none: userAgentData emptied, but the property can't be removed
    assert ch.plan == "UNSUPPORTED" and "no Client Hints" in ch.reason
    assert r.env.client_hints is not None and r.env.client_hints.brands == [] and r.env.client_hints.mobile is False
    assert r.env.client_hints.full_version_list == []  # explicitly empty, not left to the build
    assert r.env.languages == ["en-GB", "en"]  # what Chromium can apply still applies
    assert rows(r)["cpu.device_memory_gb"].plan == "NOT_REQUESTED"  # Safari did not report it


def test_foreign_engine_warns_it_is_not_reproducible():
    # a WebKit device on a Chromium (Blink) host: string-level only, flagged for the user
    r = resolve(profile(), {"s1": doc("macos_safari_m1")}, host(os_name="linux"))
    issue = next(i for i in r.issues if i.code == "engine_not_reproducible")
    assert issue.severity == "warning" and "webkit" in issue.message and "Blink" in issue.message
    # macOS host today has no WebKit backend either, so it still warns
    assert any(i.code == "engine_not_reproducible" for i in resolve(profile(), {"s1": doc("macos_safari_m1")}, host(os_name="macos")).issues)
    # a Blink device is reproducible everywhere: no warning
    assert not any(i.code == "engine_not_reproducible" for i in resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host()).issues)


def test_safari_vendor_needs_the_patch_0008_feature():
    # navigator.vendor "Apple Computer, Inc." applies only on a build with the vendor feature (no DevTools override)
    r = resolve(profile(), {"s1": doc("macos_safari_m1")}, host(features=[*STOCK, "vendor"]))
    v = rows(r)["platform.vendor"]
    assert v.plan == "APPLY" and r.env.vendor == "Apple Computer, Inc." and v.mechanism == "EMULATED (LDS patch)"
    r = resolve(profile(), {"s1": doc("macos_safari_m1")}, host())  # STOCK: no vendor feature
    v = rows(r)["platform.vendor"]
    assert v.plan == "UNSUPPORTED" and "feature vendor" in v.reason and r.env.vendor is None


def test_safari_mobile_rides_on_the_client_hints_flag():
    r = resolve(profile(), {"s1": doc("macos_safari_m1", {("platform", "mobile"): True})}, host())
    assert rows(r)["platform.mobile"].plan == "APPLY"  # navigator.userAgentData.mobile carries it
    assert r.env.mobile is True and r.env.client_hints.mobile is True


def test_device_identity_leaves_out_what_the_host_cannot_show():
    gl = doc("android_chrome")
    ext = [*gl.value("gpu", "webgl.extensions"), "WEBGL_debug_shaders"]
    d = doc(
        "android_chrome",
        {("gpu", "webgl.extensions"): ext, ("gpu", "webgpu.adapter"): {"vendor": "arm", "architecture": "valhall"}},
    )
    host_gl = {"webgl.extensions": ext, "webgpu.available": False}
    r = resolve(
        profile(configuration_settings={"webgl": {"identity": "device"}}),
        {"s1": d},
        host(patched=True, webgl_host=host_gl, features=[*STOCK, "webgl_identity"]),
    )
    assert "WEBGL_debug_shaders" not in r.env.webgl_caps.ext1  # the identity patch does not offer it
    assert rows(r)["gpu.webgl.extensions.hidden_by_identity"].plan == "UNSUPPORTED"
    assert (
        rows(r)["gpu.webgpu.adapter"].plan == "UNSUPPORTED"
        and "no WebGPU adapter" in rows(r)["gpu.webgpu.adapter"].reason
    )
    assert "webgpu" not in r.env.webgl_identity


def test_device_memory_follows_what_chrome_reports():
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", {("cpu", "device_memory_gb"): 0.5})}, host())
    row = rows(r)["cpu.device_memory_gb"]
    assert row.plan == "UNSUPPORTED" and "Chrome 157 on windows reports 2, 4, 8, 16, 32" in row.reason
    assert r.env.device_memory is None


def test_local_font_access_needs_files_under_the_captured_names():
    changes = {("fonts", "families"): ["Arial", "Courier New"], ("fonts", "method"): "local_font_access"}
    device = doc("windows_chrome_nvidia", changes)
    lib = ("Liberation Sans", "Liberation Mono")
    r = resolve(profile(), {"s1": device}, host(fonts=lib))
    # Windows answers Helvetica, Times and Courier besides, and its list names none of them
    # (and Arial Black is a style of Arial there)
    aliases = dict(r.env.fonts.aliases)
    assert aliases.pop("Times") and aliases == {"Arial": "Liberation Sans", "Arial Black": "Liberation Sans",
                                                "Courier New": "Liberation Mono", "Courier": "Liberation Mono",
                                                "Helvetica": "Liberation Sans"}  # fmt: skip
    row = rows(r)["fonts.families"]
    assert row.plan == "UNSUPPORTED" and "Local Font Access" in row.reason and "font library" in row.reason
    mixed = rows(resolve(profile(), {"s1": device}, host(fonts=(*lib, "Arial"))))["fonts.families"]
    assert mixed.plan == "APPLY" and mixed.requested == ["Arial"] and "rendering aliases" in mixed.reason
    changes.update({("fonts", "method"): "probe", ("fonts", "complete"): False})
    probe = rows(resolve(profile(), {"s1": doc("windows_chrome_nvidia", changes)}, host(fonts=lib)))["fonts.families"]
    assert probe.plan == "APPLY" and probe.requested == ["Arial", "Courier New"]


def test_fonts_intersection_and_empty_set_guard():
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(fonts=("arial", "Verdana", "DejaVu Sans")))
    assert {"Verdana", "arial"} <= set(r.env.fonts.families)  # host spelling
    # a family of the device is measured as present through a stand-in, named: Segoe UI through Arial's
    # metrics, not the wide DejaVu Sans (system-ui 147.86 on Windows, §10.5); one the set has no stand-in for stays
    # missing, never in a host font such as DejaVu Sans
    assert r.env.fonts.aliases["Segoe UI"] == "arial" and "DejaVu Sans" not in r.env.fonts.aliases.values()
    assert "Calibri" in rows(r)["fonts.missing"].source
    assert "Segoe UI → arial (humanist)" in rows(r)["fonts.families"].reason
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(fonts=("Noto Sans Adlam",)))  # no Latin font
    assert "Segoe UI" in rows(r)["fonts.missing"].source and "font library" in rows(r)["fonts.missing"].alternative

    # an iPhone's set: script fonts only here; its core families render in metric-compatible ones, never in Adlam
    ios = {("fonts", "families"): ["Helvetica", "Times New Roman", "Courier", "Noto Sans Adlam", "Menlo"],
           ("fonts", "method"): "probe", ("fonts", "complete"): False}  # fmt: skip
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", ios)}, host(fonts=("Noto Sans Adlam", "Liberation Sans",
                                                                            "Liberation Serif", "Liberation Mono")))
    assert r.env.fonts.aliases == {"Courier": "Liberation Mono", "Helvetica": "Liberation Sans", "Menlo": "Liberation Mono",
                                   "Times New Roman": "Liberation Serif"}  # fmt: skip
    assert r.env.fonts.families == ["Courier", "Helvetica", "Menlo", "Noto Sans Adlam", "Times New Roman"]
    reason = rows(r)["fonts.families"].reason
    assert "Helvetica → Liberation Sans" in reason and "Menlo → Liberation Mono (mono)" in reason

    probe = {("fonts", "complete"): False, ("fonts", "method"): "probe"}
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", probe)}, host(fonts=("Arial",)))
    assert rows(r)["fonts.complete"].plan == "INFO"  # a probe is not the full list

    # Android: its release's fonts.xml over this host's files (tests/unit/test_font_platform.py), none here
    r = resolve(profile(), {"s1": doc("android_chrome")}, host(fonts=("DejaVu Sans",)))
    assert r.env.fonts is None and rows(r)["fonts.families"].plan == "UNSUPPORTED"
    assert "fonts.xml" in rows(r)["fonts.families"].reason and "adb pull" in rows(r)["fonts.families"].alternative
    android = validate_profile(profile(configuration_settings=DEVICE_GPU), {"s1": doc("android_chrome")},
                               host(features=GPU_STRINGS))  # fmt: skip
    assert android.status == "UNSUPPORTED"

    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(fonts=("Arial",), os_name="windows"))
    assert r.env.fonts is None and "fontconfig" in rows(r)["fonts.families"].reason  # a build without win-0033
    windows = host(fonts=("Arial",), os_name="windows", features=[*STOCK, "font_platform"])
    windows.chromium_fontconfig = True  # win-0033: the LDS Chromium's fontconfig (feature font_platform)
    assert "Arial" in resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, windows).env.fonts.families


def test_webgl_caps_restrict_to_min_of_host_and_target():
    """Patch 0005 alone (no 0020): the size limits only, each at most the host's; the rest says what is missing."""
    phone = merge_limits(
        doc("android_chrome").value("gpu", "webgl.limits"), doc("android_chrome").value("gpu", "webgl2.limits")
    )
    host_gl = {
        "webgl.extensions": ["ANGLE_instanced_arrays", "WEBGL_multi_draw"],
        "webgl.limits": {"MAX_TEXTURE_SIZE": 16384, "MAX_VERTEX_ATTRIBS": 16, "MAX_CUBE_MAP_TEXTURE_SIZE": 8192},
        "webgl2.limits": {"MAX_TEXTURE_SIZE": 16384, "MAX_3D_TEXTURE_SIZE": 2048, "MAX_SAMPLES": 4},
    }
    on_gpu = profile(configuration_settings={"webgl": {"backend": "gpu"}})  # auto: SwiftShader for another OS
    r = resolve(on_gpu, {"s1": doc("android_chrome")}, host(patched=True, webgl_host=host_gl))
    caps = r.env.webgl_caps
    assert caps.webgl2 is True and caps.limits["MAX_TEXTURE_SIZE"] == 8192  # the phone's lower limit
    assert set(caps.limits) <= set(SIZE_LIMITS) and caps.limits["MAX_CUBE_MAP_TEXTURE_SIZE"] == phone[
        "MAX_CUBE_MAP_TEXTURE_SIZE"
    ]  # equal on the host: applied and checked all the same
    phone_ext = set(doc("android_chrome").value("gpu", "webgl.extensions"))
    # only what the host has: the rest cannot appear either way and gets the missing_on_host row
    assert caps.ext1 == sorted(phone_ext & set(host_gl["webgl.extensions"]))
    assert rows(r)["gpu.webgl.extensions"].requested == caps.ext1
    assert rows(r)["gpu.webgl.limits.MAX_TEXTURE_SIZE"].mechanism == "NATIVE (LDS patch)"
    assert rows(r)["gpu.webgl.extensions.missing_on_host"].plan == "UNSUPPORTED"
    attribs = rows(r)["gpu.webgl.limits.MAX_VERTEX_ATTRIBS"]  # shader-visible: patch 0020's
    assert attribs.plan == "UNSUPPORTED" and "0020" in attribs.reason
    line = rows(r)["gpu.webgl.limits.ALIASED_LINE_WIDTH_RANGE"]  # no integer limit LDS sets
    assert line.plan == "UNSUPPORTED" and "no mechanism" in line.reason

    host_gl["webgl.limits"]["MAX_TEXTURE_SIZE"] = 4096
    r = resolve(on_gpu, {"s1": doc("windows_chrome_nvidia")}, host(patched=True, webgl_host=host_gl))
    row = rows(r)["gpu.webgl.limits.MAX_TEXTURE_SIZE"]
    assert row.plan == "UNSUPPORTED" and "lowers capabilities only" in row.reason
    assert "MAX_TEXTURE_SIZE" not in r.env.webgl_caps.limits

    r = resolve(
        profile(configuration_settings={"webgl": {"extensions": "host", "limits": "host"}}),
        {"s1": doc("android_chrome")},
        host(patched=True),
    )
    assert r.env.webgl_caps is None and rows(r)["gpu.webgl.extensions"].plan == "NOT_REQUESTED"


def test_the_values_extensions_add_are_lowered_on_a_build_that_can():
    """Section 7: the capture's webgl.extension_parameters join the caps' limits on a build with patch 0020's
    webgl_caps_ext_params (point size, cull distances...), never on an older one; a range in an old capture's limits
    is not mistaken for one (its minimum is not a maximum)."""
    d = json.loads((FIXTURES / "android_chrome.json").read_text())
    params = {"webgl.core.ALIASED_POINT_SIZE_RANGE": [1, 511], "webgl2.WEBGL_clip_cull_distance.MAX_CULL_DISTANCES_WEBGL": 0}
    d["observations"].append({"category": "gpu", "name": "webgl.extension_parameters", "value": params,
                              "status": "available", "source": "WebGL", "method": "api", "note": ""})  # fmt: skip
    phone = DeviceSnapshotDoc.model_validate(d)
    feats = [*STOCK, "webgl_caps_angle", "webgl_caps_ext_params"]
    limits = resolve(profile(), {"s1": phone}, host(patched=True, features=feats)).env.webgl_caps.limits
    assert (limits["ALIASED_POINT_SIZE_RANGE"], limits["MAX_CULL_DISTANCES_WEBGL"]) == (511, 0)
    assert "ALIASED_LINE_WIDTH_RANGE" not in limits  # the old capture's [1, x] in webgl.limits
    older = resolve(profile(), {"s1": phone}, host(patched=True, features=[*STOCK, "webgl_caps_angle"]))
    assert "ALIASED_POINT_SIZE_RANGE" not in older.env.webgl_caps.limits


def test_without_patch_0005_only_html_canvas_webgl2_off_applies():
    r = resolve(profile(configuration_settings={"webgl": {"webgl2": False}}), {"s1": doc("android_chrome")}, host())
    assert r.env.webgl_caps.model_dump() == {
        "webgl2": False,
        "ext1": None,
        "ext2": None,
        "limits": {},
        "precision": {},
        "samples": {},
        "webkit_limits": {},
    }
    assert "OffscreenCanvas" in rows(r)["gpu.webgl2.available"].reason
    assert rows(r)["gpu.webgl2.available"].plan == "UNSUPPORTED"
    for name in ("gpu.webgl.extensions", "gpu.webgl.limits"):
        assert rows(r)[name].plan == "UNSUPPORTED" and "patch 0005" in rows(r)[name].reason


def test_gpu_strings_are_never_substituted():
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(patched=True))
    own = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(patched=True, os_name="windows"))
    assert rows(own)["gpu.webgpu"].plan == "INFO"  # the host's own adapter, as the device had one
    for name in ("gpu.webgl.unmasked_renderer", "gpu.webgl.unmasked_vendor"):
        assert rows(r)[name].plan == "UNSUPPORTED" and rows(r)[name].requested is None
        assert rows(r)[name].reason and rows(r)[name].alternative  # AC-015
    assert "not substituted" in rows(r)["gpu.webgl.unmasked_renderer"].reason
    for mode in ("host", "masked", "device"):  # every Chrome reports 'WebKit' / 'WebKit WebGL': nothing unsupported
        got = rows(
            resolve(
                profile(configuration_settings={"webgl": {"identity": mode}}),
                {"s1": doc("windows_chrome_nvidia")},
                host(patched=True),
            )
        )
        assert (got["gpu.webgl.vendor"].source, got["gpu.webgl.renderer"].source) == ("WebKit", "WebKit WebGL")
        for name in ("gpu.webgl.vendor", "gpu.webgl.renderer"):
            assert got[name].plan == "INFO" and "alike on every device" in got[name].reason, (mode, got[name])
    assert "NVIDIA" not in json.dumps(r.env.model_dump(mode="json"))


def test_throttling_rows():
    perf = {"mode": "manual", "cpu_rate": 4, "categories": ["cpu", "runtime", "gpu", "audio"]}
    r = resolve(
        profile(enabled_adapters={"performance": True}, performance_settings=perf),
        {"s1": doc("android_chrome")},
        host(features=[*STOCK, "cpu_throttling"]),
    )
    assert r.env.cpu_throttling_rate == 4 and rows(r)["cpu_throttling_rate"].mechanism == "NATIVE (LDS patch)"
    audio = rows(r)["throttling.audio"]
    assert audio.plan == "UNSUPPORTED" and "JavaScript threads" in audio.reason
    # no DevTools fallback: a build without patch 0070 does not throttle
    old = resolve(profile(enabled_adapters={"performance": True}, performance_settings=perf),
                  {"s1": doc("android_chrome")}, host())  # fmt: skip
    assert old.env.cpu_throttling_rate is None and rows(old)["cpu_throttling_rate"].plan == "UNSUPPORTED"
    gpu = rows(r)["throttling.gpu"]  # the GPU process's cgroup quota needs a delegated cgroup
    assert gpu.plan == "UNSUPPORTED" and "Delegate=yes" in gpu.reason and r.env.gpu_throttling_rate is None
    delegated = host()
    delegated.cpu_quota = True
    r = resolve(
        profile(enabled_adapters={"performance": True}, performance_settings=perf),
        {"s1": doc("android_chrome")},
        delegated,
    )
    gpu = rows(r)["throttling.gpu"]  # manual: the profile's rate for the GPU process too
    assert (gpu.plan, gpu.requested, gpu.mechanism, gpu.accuracy) == ("APPLY", 4, "NATIVE (OS cgroup cpu.max)", "plausible")
    assert r.env.gpu_throttling_rate == 4
    h = host(features=[*STOCK, "cpu_throttling"])
    cal = {
        "host": h.key,
        "target_snapshot_id": "s1",
        "rate": 1,
        "error": 0.6,
        "tolerance": 0.25,
        "status": "unsupported",
        "measured_at": "2026-11-14T10:00:00Z",
    }
    r = resolve(
        profile(enabled_adapters={"performance": True}, performance_settings={"mode": "relative", "calibration": cal}),
        {"s1": doc("windows_chrome_nvidia")},
        h,
    )
    assert (
        rows(r)["cpu_throttling_rate"].plan == "UNSUPPORTED" and "accelerate" in rows(r)["cpu_throttling_rate"].reason
    )
    r = resolve(
        profile(enabled_adapters={"performance": True}, performance_settings={"mode": "relative"}),
        {"s1": doc("android_chrome")},
        h,
    )
    assert r.env.cpu_throttling_rate == 1.0 and "calibrates" in rows(r)["cpu_throttling_rate"].reason
    # a calibration against another target (the target changed since) is not this profile's rate
    other = cal | {"target_snapshot_id": "OTHER", "rate": 6, "error": 0.1, "status": "within_tolerance"}
    r = resolve(
        profile(
            enabled_adapters={"performance": True}, performance_settings={"mode": "relative", "calibration": other}
        ),
        {"s1": doc("android_chrome")},
        h,
    )
    assert r.env.cpu_throttling_rate == 1.0 and "not calibrated" in rows(r)["cpu_throttling_rate"].reason
    r = resolve(
        profile(
            enabled_adapters={"performance": True},
            performance_settings={"mode": "relative", "calibration": other | {"target_snapshot_id": "s1"}},
        ),
        {"s1": doc("android_chrome")},
        h,
    )
    assert r.env.cpu_throttling_rate == 6 and "calibrated: within_tolerance" in rows(r)["cpu_throttling_rate"].reason


def test_a_gpu_and_a_cpu_no_device_pairs_are_refused_by_name():
    """an Apple GPU only with Apple silicon, an ARM SoC's GPU only with an ARM CPU, an Intel, AMD or
    NVIDIA GPU in a Mac only with an Intel CPU: the error names the pair; fitting pairs and a host class pass."""
    m4 = "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)"  # Chrome's; Safari's "Apple GPU": any
    m1 = doc("macos_safari_m1", {("gpu", "webgl.unmasked_renderer"): m4})
    d = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    arch = next(o for o in d["observations"] if o["category"] == "platform" and o["name"] == "architecture")
    arch |= {"value": "x86", "status": "available"}  # an Intel Mac
    intel_mac = DeviceSnapshotDoc.model_validate(d)

    def codes(snaps, **cfg):
        p = profile(configuration_settings=cfg)
        return {i.code: i for i in validate_profile(p, snaps, host(features=GPU_STRINGS)).issues}

    bad = codes({"s1": m1, "s2": intel_mac}, sources={"cpu": "s2"})["gpu_cpu_mismatch"]
    assert bad.severity == "error" and "Apple M4, Unspecified Version)' with an x86 CPU" in bad.message
    assert "Apple silicon" in bad.message
    assert "gpu_cpu_mismatch" not in codes({"s1": doc("macos_safari_m1")}, cpu={"cpu_class": "x64-ml3"})
    assert "gpu_cpu_mismatch" in codes({"s1": m1}, cpu={"cpu_class": "x64-ml3"})
    assert "gpu_cpu_mismatch" not in codes({"s1": m1}, cpu={"cpu_class": "arm64-apple"})
    assert "gpu_cpu_mismatch" not in codes({"s1": m1}, cpu={"cpu_class": "host"})  # this host's own: not judged
    radeon = doc("macos_safari_m1", {("gpu", "webgl.unmasked_renderer"): "AMD Radeon Pro 5500M OpenGL Engine"})
    assert "an Intel CPU" in codes({"s1": radeon}, cpu={"cpu_class": "arm64-apple"})["gpu_cpu_mismatch"].message
    adreno = doc("windows_chrome_nvidia", {("gpu", "webgl.unmasked_renderer"): "ANGLE (Qualcomm, Qualcomm(R) Adreno(TM) "
                                           "X1-85 GPU Direct3D11 vs_5_0 ps_5_0, D3D11)", ("gpu", "webgpu.adapter"): None})
    assert "ARM SoC" in codes({"s1": adreno}, cpu={"cpu_class": "x64-ml3"})["gpu_cpu_mismatch"].message
    snapdragon = doc("windows_chrome_nvidia", {("gpu", "webgl.unmasked_renderer"): "ANGLE (Qualcomm, Qualcomm(R) "
                     "Adreno(TM) X1-85 GPU Direct3D11 vs_5_0 ps_5_0, D3D11)", ("gpu", "webgpu.adapter"): None,
                     ("platform", "architecture"): "arm"})  # fmt: skip
    assert "gpu_cpu_mismatch" not in codes({"s1": snapdragon}, cpu={"cpu_class": "arm64"})  # Windows on Snapdragon
    # Chrome says arm there even for an x64 build: an x86 UA-CH with an Adreno is no device's
    assert "UA-CH" in codes({"s1": adreno}, cpu={"cpu_class": "arm64"})["gpu_cpu_mismatch"].message
    assert "gpu_cpu_mismatch" not in codes({"s1": doc("windows_chrome_nvidia")})  # NVIDIA in an x86 PC
    # the architecture pages read comes from the platform category: an Intel Mac's x86 with an M4, either way round
    m4_chrome = doc("macos_safari_m1", {("gpu", "webgl.unmasked_renderer"): m4, ("browser", "engine"): "blink"})
    for snaps, sources in (({"s1": m4_chrome, "s2": intel_mac}, {"platform": "s2"}),
                           ({"s1": intel_mac, "s2": m4_chrome}, {"gpu": "s2", "cpu": "s2"})):  # fmt: skip
        bad = codes(snaps, sources=sources)["gpu_cpu_mismatch"]
        assert "with an x86 CPU (the platform's UA-CH architecture)" in bad.message, bad.message
        bad = codes(snaps, sources=sources, cpu={"cpu_class": "host"})["gpu_cpu_mismatch"]  # pages still read x86
        assert "UA-CH" in bad.message


def test_composite_profiles():
    win, android = doc("windows_chrome_nvidia"), doc("android_chrome")
    other_win = doc("windows_chrome_nvidia", {("display", "screen_width"): 2560})
    p = profile(configuration_settings={"sources": {"display": "s2"}, **DEVICE_GPU})
    r = resolve(p, {"s1": win, "s2": other_win}, host(features=GPU_STRINGS))
    assert r.composite and r.sources["display"] == "s2" and r.env.screen.width == 2560
    # a Windows device on this Linux fixture host without Windows fonts: also core_fonts (test_core_fonts)
    assert [i.code for i in r.issues if i.code != "core_fonts"] == ["composite"]
    assert validate_profile(p, {"s1": win, "s2": other_win}, host(features=GPU_STRINGS)).status != "INVALID"

    # values only from devices of the profile's own platform (Sessions and the API refuse it)
    rep = validate_profile(p, {"s1": win, "s2": android}, host(features=GPU_STRINGS))
    bad = next(i for i in rep.issues if i.code == "foreign_platform")
    assert rep.status == "INVALID" and bad.parameter == "configuration_settings.sources.display"
    assert "android device; a windows profile" in bad.message
    safari = doc("windows_chrome_nvidia", {("browser", "engine"): "webkit"})  # one platform, two engines
    rep = validate_profile(p, {"s1": win, "s2": safari}, host(features=GPU_STRINGS))
    assert "contradictory_composite" in {i.code for i in rep.issues} and "foreign_platform" not in str(rep.issues)

    # a foreign-family platform source (Edge): the UA string is applied verbatim, but its Client Hints brand is not forged
    edge_ua = win.value("platform", "user_agent") + " Edg/131.0.0.0"
    edge = doc("windows_chrome_nvidia", {("browser", "family"): "edge", ("platform", "user_agent"): edge_ua})
    r = resolve(profile(configuration_settings={"sources": {"platform": "s2"}}), {"s1": win, "s2": edge}, host())
    ua = rows(r)["platform.user_agent"]
    assert ua.plan == "APPLY" and r.env.user_agent == edge_ua  # verbatim, not templated to this build
    assert rows(r)["client_hints"].plan == "UNSUPPORTED" and r.env.client_hints.brands == []
    # Samsung Internet 30's brand "Samsung Browser", read as Chrome by collectors up to 1.11.0: its UA token decides
    s26_ua = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/30.0 "
              "Chrome/143.0.0.0 Mobile Safari/537.36")  # fmt: skip
    s26 = doc("android_chrome", {("platform", "user_agent"): s26_ua})
    r = resolve(profile(), {"s1": s26}, host())
    assert r.env.user_agent == s26_ua and r.env.client_hints.brands == []  # its brand list does not name it
    # with its own brand list captured (a Samsung A37's Samsung Internet 29): that list verbatim, as its UA
    brands = [{"brand": "Chromium", "version": "136"}, {"brand": "Samsung Internet", "version": "29.0"},
              {"brand": "Not.A/Brand", "version": "99"}]  # fmt: skip
    full = [{"brand": "Chromium", "version": "136.0.7103.127"}, {"brand": "Samsung Internet", "version": "29.0.2.76"},
            {"brand": "Not.A/Brand", "version": "99.0.0.0"}]  # fmt: skip
    ua_data = {"brands": brands, "mobile": True, "platform": "Android",
               "high_entropy": {"fullVersionList": full, "model": "SM-A376B", "platformVersion": "16.0.0"}}  # fmt: skip
    raw = json.loads((FIXTURES / "android_chrome.json").read_text())  # collector 1.0: no ua_data of its own
    raw["observations"].append({**raw["observations"][0], "category": "platform", "name": "ua_data", "value": ua_data})
    for o in raw["observations"]:
        o["value"] = {"user_agent": s26_ua, "family": "samsung"}.get(o["name"], o["value"])
    a37 = DeviceSnapshotDoc.model_validate(raw)
    ch = resolve(profile(), {"s1": a37}, host()).env.client_hints
    assert [b.model_dump() for b in ch.brands] == brands and ch.full_version_list[1].version == "29.0.2.76"
    assert (ch.platform, ch.platform_version, ch.model, ch.mobile) == ("Android", "16.0.0", "SM-A376B", True)

    # a composed source that does not exist (deleted, or a bad import): an error, not a crash
    for p in (
        profile(configuration_settings={"sources": {"platform": "gone"}}),
        profile(configuration_settings={"sources": {"browser": "gone"}}),
    ):
        r = resolve(p, {"s1": win}, host())
        assert "missing_snapshot" in {i.code for i in r.issues}
        assert validate_profile(p, {"s1": win}, host()).status == "INVALID"
    r = resolve(profile(configuration_settings={"sources": {"platform": "gone"}}), {"s1": win}, host())
    assert rows(r)["platform.user_agent"].plan == "UNSUPPORTED" and "missing" in rows(r)["platform.user_agent"].reason
    rep = validate_profile(profile(), {"s1": win}, host(), {"s1": "INVALID"})
    assert rep.status == "INVALID" and "source_invalid" in {i.code for i in rep.issues}


def test_overrides_never_touch_the_snapshot():
    p = profile(configuration_settings={"browser": {"timezone": "Asia/Tokyo", "follow_exit": False},
                                        "display": {"device_scale_factor": 2}})  # fmt: skip
    d = doc("windows_chrome_nvidia")
    r = resolve(p, {"s1": d}, host())
    assert r.env.timezone == "Asia/Tokyo" and rows(r)["browser.timezone"].reason == "overridden in the profile"
    assert rows(r)["browser.timezone"].source == "Europe/Berlin" and d.value("browser", "timezone") == "Europe/Berlin"
    assert r.env.device_scale_factor == 2


def test_a_build_without_the_patch_features_applies_none_of_them():
    fonts = ("Arial", "Segoe UI", "Verdana")
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(features=[], fonts=fonts))
    for name, key in (("cpu.device_memory_gb", "device_memory"), ("display.color_depth", "color_depth")):
        row = rows(r)[name]
        assert row.plan == "UNSUPPORTED" and row.mechanism == "UNSUPPORTED" and key in row.reason and row.alternative
        assert getattr(r.env, key) is None  # never claimed, never sent
    assert rows(r)["platform.user_agent"].mechanism == "NATIVE"  # Chromium's own --user-agent; no DevTools fallback
    for name in ("platform.navigator_platform", "cpu.logical_processors", "browser.locale"):  # patch-only values
        assert rows(r)[name].plan == "UNSUPPORTED" and rows(r)[name].mechanism == "UNSUPPORTED", name
    # screen and viewport are patch 0012 switches: no DevTools device metrics on a build without them
    for name, key in (("display.screen", "screen"), ("display.viewport", "viewport")):
        assert rows(r)[name].plan == "UNSUPPORTED" and getattr(r.env, key) is None, name
    patched = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(fonts=fonts))
    assert rows(patched)["display.screen"].mechanism == "NATIVE (LDS patch)" and patched.env.screen is not None
    assert all(x.mechanism not in ("UNSUPPORTED", "UNAVAILABLE") for x in r.rows if x.plan == "APPLY")

    # WebGL caps without a build listing webgl_caps: the webgl adapter applies nothing but this host's GPU strings,
    # which a Windows profile may not take on this Linux host
    assert rows(r)["gpu.backend"].requested == "swiftshader"  # another OS: SwiftShader's stock switches (two modes)
    plain = validate_profile(profile(), {"s1": doc("windows_chrome_nvidia")}, host(fonts=fonts))
    assert plain.status == "INVALID" and {i.code for i in plain.issues if i.severity == "error"} == {"host_platform"}
    rep = validate_profile(profile(configuration_settings=DEVICE_GPU), {"s1": doc("windows_chrome_nvidia")},
                           host(patched=True, fonts=fonts, features=GPU_STRINGS))  # fmt: skip
    assert rep.status == "PARTIALLY_VALID"
    off = profile(configuration_settings={"webgl": {"backend": "disabled"}})
    assert rows(resolve(off, {"s1": doc("windows_chrome_nvidia")}, host()))["gpu.backend"].plan == "APPLY"


def test_a_session_the_build_refuses_is_invalid_with_the_422_reason():
    """Sessions.create refuses these with 422 and this code: the plan says so instead of planning host values."""
    snaps, seed = {"s1": doc("windows_chrome_nvidia")}, "0" * 32
    noise = profile(configuration_settings={"noise": "profile", "noise_seed": seed})
    masked = profile(configuration_settings={"webgl": {"identity": "masked"}})
    unverified = HostInfo("linux", {**host().build, "features": [], "unverified": "sha mismatch"}, True, set())
    for code, p, h in (
        ("noise_unsupported", noise, host()),
        ("webgl_identity_unsupported", masked, host()),
        ("build_unverified", profile(), unverified),
    ):
        rep = validate_profile(p, snaps, h)
        assert rep.status == "INVALID" and code in {i.code for i in rep.issues if i.severity == "error"}, (code, rep)
    both = profile(configuration_settings={"noise": "profile", "noise_seed": seed, **DEVICE_GPU})
    rep = validate_profile(both, snaps, host(features=[*STOCK, "profile_noise", "webgl_identity"]))
    assert rep.status != "INVALID", rep


def test_the_captured_zone_is_left_to_the_session_exit():
    """A zone is location state; a lab profile without its own zone does not apply the captured one."""
    snap = {"s1": doc("windows_chrome_nvidia")}
    r = resolve(profile(), snap, host())
    row = rows(r)["browser.timezone"]
    assert r.env.timezone is None and "timezone" not in r.env.model_fields_set
    assert row.plan == "INFO" and row.source == "Europe/Berlin" and "takes its zone from its network" in row.reason
    explicit = resolve(profile(configuration_settings={"browser": {"timezone": "Asia/Tokyo", "follow_exit": False}}),
                       snap, host())  # fmt: skip
    assert explicit.env.timezone == "Asia/Tokyo" and rows(explicit)["browser.timezone"].plan == "APPLY"
    # follow_exit (the default): the exit's zone even over an explicit one, and the browser profile
    # of the session gets the flag; its languages and locale are the exit's country's at start
    follows = resolve(profile(configuration_settings={"browser": {"timezone": "Asia/Tokyo"}}), snap, host())
    assert follows.env.timezone is None and follows.env.follow_exit is True
    assert rows(follows)["browser.timezone"].plan == "INFO" and "exit" in rows(follows)["browser.languages"].reason
    assert resolve(profile(configuration_settings={"browser": {"follow_exit": False}}), snap, host()).env.follow_exit is False


def test_a_google_chrome_capture_gets_google_chromes_brand_lists_from_the_build():
    """Patch 0060 (ch_brand): a capture whose brands named Google Chrome asks the build for that browser's lists (its
    brand, Chromium and the GREASE entry in the order of the build's major); a Chromium build's capture, or a build
    without the patch, keeps the build's own."""
    feats = [*STOCK, "ch_build_grease", "ch_brand"]
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(features=feats))
    assert r.env.client_hints.brand == "Google Chrome" and r.env.client_hints.brands is None
    assert "Google Chrome's as this build's version sends them" in rows(r)["client_hints"].reason
    assert resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(features=[*STOCK, "ch_build_grease"])
                   ).env.client_hints.brand is None  # fmt: skip
    chromium = json.loads((FIXTURES / "capture-host.json").read_text())  # "Chromium build (no vendor brand)"
    r = resolve(profile(), {"s1": DeviceSnapshotDoc.model_validate(chromium)}, host(features=feats))
    assert r.env is None or r.env.client_hints is None or r.env.client_hints.brand is None


def test_an_apple_devices_system_font_names_draw_in_the_librarys_sf():
    """macOS's SF (SFNS.ttf, fontconfig family "System Font") in the library: a Mac's Chrome draws BlinkMacSystemFont
    in it (system-ui by the stock --system-font-family), not -apple-system (Chrome 158 on macOS has no such
    family, the standard font draws it), Safari -apple-system only (patch 0036's names alias it); its own name is never
    one of the set's, so it stays hidden; nothing for Windows."""
    from lds.runtime import webkit
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    lib = ("Arial", "Helvetica", "System Font", "American Typewriter")
    mac = {("platform", "os_family"): "macos", ("fonts", "families"): ["Arial", "Helvetica"]}
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib))
    assert r.env.fonts.aliases.get("BlinkMacSystemFont") == "System Font"
    assert "-apple-system" not in r.env.fonts.aliases and "-apple-system" not in r.env.fonts.families
    assert "System Font" not in r.env.fonts.families
    row = next(x for x in r.rows if x.parameter == "fonts.families")  # what the capture lists: no CSS alias names
    assert row.requested == ["Arial", "Helvetica"]
    env = BrowserEnvironmentConfig(user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/158.0.0.0",
                                   client_hints={"platform": "macOS"})  # fmt: skip
    names = [*r.env.fonts.families, *r.env.fonts.aliases]
    assert emulation.system_font_family(env, names) == "BlinkMacSystemFont"  # the flag names the alias
    assert emulation.platform_aliases(env, names) == {}  # never BlinkMacSystemFont -> itself
    safari = resolve(profile(), {"s1": doc("macos_safari_m1")}, host(fonts=lib))
    assert safari.env.fonts.aliases.get("-apple-system") == "System Font"
    assert "BlinkMacSystemFont" not in safari.env.fonts.aliases  # Safari has no such name
    fams, aliases = safari.env.fonts.families, safari.env.fonts.aliases
    assert webkit.apple_system_family([*fams, *aliases.values()]) == "System Font"
    win = resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host(fonts=lib))
    assert not {"BlinkMacSystemFont", "-apple-system"} & set(win.env.fonts.aliases)


def test_an_iphone_draws_times_in_times_new_roman():
    """iOS has no Times: an iPhone's Times (Safari's default and serif family) is the library's Times New Roman, not
    the Mac's Times file of the same name; a Mac keeps its own Times."""
    lib = ("Times", "Times New Roman", "Helvetica")
    ios = {("platform", "os_family"): "ios", ("fonts", "families"): ["Times", "Times New Roman", "Helvetica"]}
    r = resolve(profile(), {"s1": doc("macos_safari_m1", ios)}, host(fonts=lib))
    assert r.env.fonts.aliases["Times"] == "Times New Roman" and "Times" in r.env.fonts.families
    mac = resolve(profile(), {"s1": doc("macos_safari_m1", {("fonts", "families"): ["Times", "Helvetica"]})},
                  host(fonts=lib))  # fmt: skip
    assert "Times" not in mac.env.fonts.aliases


def test_safari_draws_windows_chinese_names_in_its_own_families():
    """Safari 27.2 on a MacBook finds SimSun and Microsoft JhengHei (WebKit's Cocoa
    platformAlternateFamilyName: Songti SC, PingFang TC), its Chrome neither: the set aliases them to those families
    (PingFang TC's own stand-in where PingFang is an alias), not to the most similar Noto face."""
    lib = ("Songti SC", "Heiti TC", "Helvetica", "Noto Serif CJK SC", "Noto Sans CJK TC")
    fams = {("fonts", "families"): ["Helvetica", "Songti SC", "PingFang TC", "SimSun", "Microsoft JhengHei"]}
    r = resolve(profile(), {"s1": doc("macos_safari_m1", fams)}, host(fonts=lib))
    assert r.env.fonts.aliases["SimSun"] == "Songti SC" and r.env.fonts.aliases["Microsoft JhengHei"] == "Heiti TC"
    assert "fonts.missing" not in rows(r)


def test_a_session_gets_the_devices_microphone_under_its_names():
    """A device that listed a microphone gets LDS's silent virtual one under its own names (not Chrome's
    "Default - ..." entries), unless the base profile sets the microphone or there is no PulseAudio."""
    from lds.devicelab.sessions import device_microphone

    mac = [{"kind": "audioinput", "label": "Микрофон MacBook Air (Built-in)", "facing": None},
           {"kind": "audioinput", "label": "По умолчанию - Микрофон MacBook Air (Built-in)", "facing": None},
           {"kind": "videoinput", "label": "Камера MacBook Air (0000:0001)", "facing": None},
           {"kind": "audiooutput", "label": "По умолчанию - Динамики MacBook Air (Built-in)", "facing": None}]  # fmt: skip
    d = doc("windows_chrome_nvidia", {("capabilities", "media_devices"): mac})
    media = device_microphone(d, None, True)
    assert (media["microphone"], media["microphone_source"], media["microphone_label"], media["speakers_label"]) == (
        "virtual", {"kind": "silence"}, "Микрофон MacBook Air (Built-in)", "Динамики MacBook Air (Built-in)")
    assert media["microphone_default_index"] == 1  # its Chrome ranks the microphone before "Default - ..."
    phone = doc("windows_chrome_nvidia", {("capabilities", "media_devices"): [{"kind": "audioinput", "label": ""}]})
    assert device_microphone(phone, None, True)["microphone_label"] == "Microphone"  # no permission, no names
    wav = f"{Path('/').resolve()}a.wav"  # absolute on this OS (Windows: a drive's root)
    assert device_microphone(d, {"microphone": "fake_file", "microphone_file": wav}, True) is None
    tone = {"microphone": "virtual", "microphone_source": {"kind": "file", "path": wav}}
    media = device_microphone(d, tone, True)  # the base's sound under the device's names
    assert (media["microphone_source"]["path"], media["microphone_label"]) == (wav, "Микрофон MacBook Air (Built-in)")
    assert device_microphone(d, {**tone, "microphone_label": "Mic"}, True) is None  # the base names its devices
    assert device_microphone(d, None, False) is None
    none = doc("windows_chrome_nvidia", {("capabilities", "media_devices"): [{"kind": "audiooutput", "label": ""}]})
    assert device_microphone(none, None, True) is None
    # Chrome on Android (a Czech Samsung A37): its own "Default" first, in the UI language, and two named
    # microphones; the one output is that "Default" alone
    a37 = [{"kind": "audioinput", "label": "Výchozí"}, {"kind": "audioinput", "label": "Speakerphone"},
           {"kind": "audioinput", "label": "Headset earpiece"}, {"kind": "videoinput", "label": "camera 1, facing front"},
           {"kind": "audiooutput", "label": "Výchozí"}]  # fmt: skip
    media = device_microphone(doc("android_chrome", {("capabilities", "media_devices"): a37}), None, True)
    assert (media["microphone_label"], media["microphone_extra_labels"], media["speakers_label"]) == (
        "Speakerphone", ["Headset earpiece"], "Speakers")
    assert media["microphone_default_index"] == 0  # Android's plain "Default" stays first
    # Safari on an iPhone: no default microphone entry; its speakers' "Default - ..." entry is not a device
    iphone = [{"kind": "audioinput", "label": "Mikrofon iPhonu"}, {"kind": "videoinput", "label": "Přední fotoaparát"},
              {"kind": "audiooutput", "label": "Výchozí - Reproduktor"}, {"kind": "audiooutput", "label": "Reproduktor"},
              {"kind": "audiooutput", "label": "Receiver"}]  # fmt: skip
    media = device_microphone(doc("macos_safari_m1", {("capabilities", "media_devices"): iphone}), None, True)
    assert (media["microphone_label"], media["microphone_extra_labels"], media["speakers_label"]) == (
        "Mikrofon iPhonu", [], "Reproduktor")


def test_a_chromium_session_gets_the_devices_camera_under_its_name():
    """A device that listed a camera gets LDS's v4l2loopback camera under its own name (Chrome's
    "(vid:pid)" suffix and what a 32-byte card label cannot hold dropped), made once and shared; none without one, and
    none where this host cannot make a v4l2loopback camera (no lds-helper)."""
    import asyncio

    from lds.core.errors import LdsError
    from lds.devicelab.sessions import device_camera, device_camera_label

    mac = [{"kind": "audioinput", "label": "Микрофон MacBook Air (Built-in)"},
           {"kind": "videoinput", "label": "Камера MacBook\u00a0Air (0000:0001)"}]  # fmt: skip
    label = device_camera_label(doc("windows_chrome_nvidia", {("capabilities", "media_devices"): mac}))
    assert label == "Камера MacBook Air" and len(label.encode()) <= 31
    long = [{"kind": "videoinput", "label": "Встроенная камера FaceTime HD (05ac:8600)"}]
    assert len(device_camera_label(doc("windows_chrome_nvidia", {("capabilities", "media_devices"): long})).encode()) <= 31
    none = [{"kind": "audioinput", "label": "x"}]
    assert device_camera_label(doc("windows_chrome_nvidia", {("capabilities", "media_devices"): none})) is None

    class Cams:
        def __init__(self, fail=False):
            self.made, self.fail = [], fail

        async def list(self):
            return self.made

        async def create(self, body, actor):
            if self.fail:
                raise LdsError("helper_unavailable", "no helper")
            cam = type("Cam", (), {"id": f"c{len(self.made)}", "name": body.name, "backend": body.backend})()
            self.made.append(cam)
            return cam

    cams = Cams()
    first = asyncio.run(device_camera(cams, label, "t"))
    assert first == asyncio.run(device_camera(cams, label, "t")) == "c0" and len(cams.made) == 1  # shared
    assert cams.made[0].name == "Device Lab · Камера MacBook Air" and cams.made[0].backend == "v4l2loopback"
    assert asyncio.run(device_camera(Cams(fail=True), label, "t")) is None


def test_an_engine_file_camera_has_the_devices_exact_name():
    """Portable, no root: with Chromium patch 0065 the session's camera is an engine-played file
    under the device's name as the page read it (Apple's NBSP, Chrome's model suffix kept apart as its descriptor
    has it), and a still photo is rendered once."""
    import asyncio
    import base64
    import json

    import pytest

    from lds.devicelab.sessions import device_camera, device_camera_label
    from lds.media.cameras import pipeline
    from lds.media.cameras.manager import file_cameras_switch
    from lds.schemas.camera import CameraBody, CameraSettings, MediaSource

    mac = [{"kind": "videoinput", "label": "Камера MacBook\u00a0Air (0000:0001)"}]
    label = device_camera_label(doc("windows_chrome_nvidia", {("capabilities", "media_devices"): mac}), exact=True)
    assert label == "Камера MacBook\u00a0Air (0000:0001)"
    switch = file_cameras_switch("/d/feed.mjpeg", label, "user")
    assert json.loads(base64.b64decode(switch.split("=", 1)[1])) == [
        {"file": "/d/feed.mjpeg", "name": "Камера MacBook\u00a0Air", "model": "0000:0001", "facing": "user"}]
    phone = json.loads(base64.b64decode(file_cameras_switch("/f.mjpeg", "camera2 1, facing front", None)[19:]))
    assert phone == [{"file": "/f.mjpeg", "name": "camera2 1, facing front"}]

    class Cams:
        def __init__(self):
            self.made = []

        async def list(self):
            return self.made

        async def create(self, body, actor):
            cam = type("Cam", (), {"id": "f0", "name": body.name, "backend": body.backend})()
            self.made.append(cam)
            return cam

    cams = Cams()
    assert asyncio.run(device_camera(cams, label, "t", file=True)) == "f0"
    assert cams.made[0].backend == "chromium_fake_capture"
    # the label rule follows the backend: a card label for v4l2loopback, the device's own for a file camera
    CameraBody(name="x", os_label=label, backend="chromium_fake_capture")
    for bad in ({"os_label": label, "backend": "v4l2loopback"}, {"os_label": "a\nb", "backend": "chromium_fake_capture"},
                {"os_label": "я" * 64, "backend": "chromium_fake_capture"}):  # fmt: skip
        with pytest.raises(ValueError):
            CameraBody(name="x", **bad)
    from lds.devicelab.sessions import microphone_wav

    assert microphone_wav({"microphone_source": {"kind": "file", "path": "/m/voice.WAV"}}) == "/m/voice.WAV"
    for media in (None, {"microphone_source": {"kind": "silence"}}, {"microphone_source": {"kind": "file", "path": "/a.mp3"}}):
        assert microphone_wav(media) is None, media  # WebKit's microphone: silence (0058)
    root = Path("/").resolve()  # absolute on this OS (Windows: a drive's root)
    image, video = MediaSource(kind="image", path=f"{root}p.jpg"), MediaSource(kind="file", path=f"{root}v.mp4")
    photo = pipeline.mjpeg_file_command("ffmpeg", image, CameraSettings(), "/o.mjpeg")
    assert "-frames:v" in photo and "-t" not in photo
    clip = pipeline.mjpeg_file_command("ffmpeg", video, CameraSettings(), "/o.mjpeg")
    assert "-t" in clip and "-frames:v" not in clip


def test_a_chromium_sessions_js_stack_follows_the_devices_recursion_depth():
    """Mac Chrome overflows a plain recursion at 12957 frames (a stack-overflow counter: 3977), LDS
    Chromium at V8's default stack at about 13890 (4281): V8's --stack-size scaled to the device's depth, never above
    V8's default; WebKit devices take JSC's option instead (engines), a device without the probe nothing."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    def with_depth(depth):
        d = json.loads((FIXTURES / "windows_chrome_nvidia.json").read_text())
        d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) != ("cpu", "js_engine")]
        d["observations"].append({"category": "cpu", "name": "js_engine", "value": {"errors": {}, "recursion_depth": depth},
                                  "status": "available", "source": "", "method": "measurement", "note": ""})  # fmt: skip
        return DeviceSnapshotDoc.model_validate(d)

    r = resolve(profile(), {"s1": with_depth(12957)}, host())
    assert r.env.js_stack_kb == round(984 * 12957 / 13890) == 918
    assert "--js-flags=--stack-size=918" in emulation.chromium_flags(r.env)
    assert resolve(profile(), {"s1": with_depth(20000)}, host()).env.js_stack_kb is None  # V8's default at most
    assert resolve(profile(), {"s1": doc("windows_chrome_nvidia", {})}, host()).env.js_stack_kb is None
    assert not any(f.startswith("--js-flags") for f in emulation.chromium_flags(BrowserEnvironmentConfig()))


def test_an_arm_devices_js_stack_is_v8s_own_on_an_arm_host(monkeypatch):
    """On a Mac host the x86 scale gives a warmed-up recursion 13291 frames where a MacBook has 15551 and
    Chrome 158 on another Mac 15549: an ARM device's frames are an ARM host's own, its stack stays V8's."""
    from lds.runtime.browser import emulation

    d = json.loads((FIXTURES / "android_chrome.json").read_text())
    d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) != ("cpu", "js_engine")]
    d["observations"].append({"category": "cpu", "name": "js_engine", "value": {"errors": {}, "recursion_depth": 12458},
                              "status": "available", "source": "", "method": "measurement", "note": ""})  # fmt: skip
    phone = DeviceSnapshotDoc.model_validate(d)
    monkeypatch.setattr(emulation, "ARM_HOST", False)  # a Mac host's own suite too
    assert resolve(profile(), {"s1": phone}, host()).env.js_stack_kb == 883  # an x86 host: the device's depth
    monkeypatch.setattr(emulation, "ARM_HOST", True)
    assert resolve(profile(), {"s1": phone}, host()).env.js_stack_kb == 952  # Android
    # the launch gives back what the switches' environment and the --lds-* switches take of the renderer's stack
    flags = ["--lds-platform=MacIntel", "--js-flags=--stack-size=984", "--lds-speech-voices=" + "v" * 30000]
    monkeypatch.setattr(emulation.sys, "platform", "darwin")
    out, moved = emulation.file_switches(flags, frozenset({"switches_file", "switches_file_long"}))
    assert moved == {"lds-speech-voices": "v" * 30000} and "--js-flags=--stack-size=1014" in out
    scaled = emulation.file_switches([*flags[2:], "--js-flags=--stack-size=883"], frozenset({"switches_file"}))[0]
    assert "--js-flags=--stack-size=883" in scaled  # an x86 host's scale was measured with them


def test_an_arm_devices_js_frames_are_arm64s_on_an_x86_host(monkeypatch):
    """On x86-64 a warmed-up recursion took 6 slots a frame where ARM64 takes 8 (20840 frames for
    the MacBook's 15551) and the capture probe 10 for 12, so no one stack fitted both; patch 0115 pads each frame as
    ARM64 does and the stack stays V8's, less what a Mac's renderer holds beyond this host's (Linux 5 KB, Windows 1 KB)."""
    from lds.runtime.browser import emulation

    def snap(fixture, **platform):
        d = json.loads((FIXTURES / fixture).read_text())
        d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) != ("cpu", "js_engine")]
        d["observations"].append({"category": "cpu", "name": "js_engine", "value": {"errors": {}, "recursion_depth": 12458},
                                  "status": "available", "source": "", "method": "measurement", "note": ""})  # fmt: skip
        for o in d["observations"]:
            if o["category"] == "platform" and o["name"] in platform:
                o["value"] = platform[o["name"]]
        return DeviceSnapshotDoc.model_validate(d)

    monkeypatch.setattr(emulation, "ARM_HOST", False)
    phone = snap("android_chrome.json")
    mac = snap("windows_chrome_nvidia.json", os_family="macos", architecture="arm")  # an Apple-silicon Mac's Chrome
    feats = [*STOCK, "arm64_frames"]
    r = resolve(profile(), {"s1": mac}, host(features=feats))
    assert (r.env.js_stack_kb, r.env.js_arm64_frames) == (979, True)
    assert any(f.startswith("--js-flags=--stack-size=979 --lds-arm64-frames") for f in emulation.chromium_flags(r.env))
    assert resolve(profile(), {"s1": mac}, host(features=feats, os_name="windows")).env.js_stack_kb == 983
    assert resolve(profile(), {"s1": phone}, host(features=feats)).env.js_stack_kb == 952
    old = resolve(profile(), {"s1": mac}, host())  # a build without 0115: the x86 scale
    assert (old.env.js_stack_kb, old.env.js_arm64_frames) == (883, False)
    x86 = resolve(profile(), {"s1": snap("windows_chrome_nvidia.json")}, host(features=feats))
    assert not x86.env.js_arm64_frames
    # the launch gives back what LDS's environment takes of the stack on macOS only: Windows keeps it off the stack, a
    # Linux renderer is forked from the zygote (a session's recursion 16190 with it given back, 40 KB too deep)
    flags = ["--lds-platform=MacIntel", "--js-flags=--stack-size=979 --lds-arm64-frames", "--lds-x=" + "v" * 3000]
    monkeypatch.setattr(emulation.sys, "platform", "darwin")
    assert "--js-flags=--stack-size=982 --lds-arm64-frames" in emulation.file_switches(flags, frozenset({"switches_file"}))[0]
    for system in ("linux", "win32"):
        monkeypatch.setattr(emulation.sys, "platform", system)
        assert flags[1] in emulation.file_switches(flags, frozenset({"switches_file"}))[0]


def test_a_macs_font_set_is_its_captured_families_with_pingfang_in_heiti():
    """The font library holds a Mac's fonts and other devices' (Roboto, Noto Serif CJK...): the set
    is the capture's families only, none of the library's others. PingFang (no file here) stands in Heiti, which draws
    Latin, so a width probe finds it; Droid Sans Fallback draws none."""
    from lds.devicelab.resolve import APPLE_SYSTEM_ALIASES

    mac_fonts = ["Helvetica", "Times", "Courier", "Al Nile", "Heiti SC", "Heiti TC", "PingFang SC", "PingFang HK"]
    h = host(fonts=(*mac_fonts[:6], "Al Bayan", "Roboto", "Droid Sans Fallback", "DejaVu Sans"))
    mac = resolve(profile(), {"s1": doc("macos_safari_m1", {("fonts", "families"): mac_fonts})}, h)
    assert mac.env is not None and mac.env.fonts is not None
    assert set(mac.env.fonts.families) - set(APPLE_SYSTEM_ALIASES["blink"]) == set(mac_fonts)
    assert mac.env.fonts.aliases["PingFang SC"] == "Heiti SC" and mac.env.fonts.aliases["PingFang HK"] == "Heiti TC"


def test_a_mac_chrome_identity_has_the_faces_of_coretexts_cascade_lists():
    """Patch 0111 walks macOS 27.2's cascade lists by family name; their system fonts that no capture's probe
    names (Noto Serif Myanmar for Myanmar after a serif face, Kefa III...) are in a Mac Chrome identity's set where the
    library has them, as on every Mac; not in a Safari or Windows identity's, nor without the build's patch."""
    mac_fonts = ["Helvetica", "Times", "Noto Sans Myanmar"]
    lib = (*mac_fonts, "Noto Serif Myanmar", "Kefa III", "Roboto")
    mac = {("platform", "os_family"): "macos", ("fonts", "families"): mac_fonts}
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib, features=[*STOCK, "coretext_cascade"]))
    assert {"Noto Serif Myanmar", "Kefa III"} <= set(r.env.fonts.families) and "Roboto" not in r.env.fonts.families
    row = next(x for x in r.rows if x.parameter == "fonts.families")
    # compared as the capture lists families: no capture's probe names them (the system font's aliases neither)
    assert row.source == mac_fonts and "Noto Serif Myanmar" not in row.requested
    old = resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib))
    assert "Noto Serif Myanmar" not in old.env.fonts.families
    safari = resolve(profile(), {"s1": doc("macos_safari_m1", {("fonts", "families"): mac_fonts})},
                     host(fonts=lib, features=[*STOCK, "coretext_cascade"]))  # fmt: skip
    assert "Noto Serif Myanmar" not in safari.env.fonts.families


def test_a_mac_cascade_does_not_publish_substitutes_the_probe_found_absent():
    from lds.devicelab.report import build_report

    changes = {("platform", "os_family"): "macos", ("fonts", "method"): "probe", ("fonts", "complete"): False,
               ("fonts", "candidates"): 554, ("fonts", "families"): ["Helvetica", "Mshtakan"]}
    lib = ("Helvetica", "Noto Sans Armenian", "Noto Sans Kannada", "Kefa III")
    h = host(fonts=lib, features=[*STOCK, "coretext_cascade", "font_platform"])
    device = doc("windows_chrome_nvidia", changes)
    r = resolve(profile(), {"s1": device}, h)
    assert set(r.env.fonts.families) == {"Helvetica", "Mshtakan", "Kefa III"}
    assert r.env.fonts.aliases == {"Mshtakan": "Noto Sans Armenian"}
    row = rows(r)["fonts.families"]
    fc = [["Helvetica"], ["Kefa III"], ["Mshtakan", "Noto Sans Armenian"]]
    assert build_report([row], device, r.env, "159", fc, None)["rows"][0]["result"] == "APPLIED"
    changes[("fonts", "families")].append("Noto Sans Armenian")
    leak = doc("windows_chrome_nvidia", changes)
    assert build_report([row], leak, r.env, "159", fc, None)["rows"][0]["result"] == "MISMATCH"


def test_a_macs_stock_families_no_probe_names_are_in_its_set():
    """A MacBook (macOS 26.7.3) loads Noto Sans Gunjala Gondi, Masaram Gondi, Noto Serif Yezidi
    and Noto Sans Canadian Aboriginal, which the capture page's probe never tries: a macOS 26+ identity's set has
    macOS's stock families where the library has them (Canadian Aboriginal: 26, not 27.2), compared as unlisted."""
    from lds.runtime.browser import emulation

    mac_fonts = ["Helvetica", "Times"]
    lib = (*mac_fonts, "Noto Sans Gunjala Gondi", "Noto Sans Canadian Aboriginal", "Roboto")

    def fonts(version):
        mac = {("platform", "os_family"): "macos", ("platform", "os_version"): version, ("fonts", "families"): mac_fonts}
        r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib))
        return r, set(r.env.fonts.families)

    r, v26 = fonts("26.7.3")
    assert {"Noto Sans Gunjala Gondi", "Noto Sans Canadian Aboriginal"} <= v26 and "Roboto" not in v26
    assert next(x for x in r.rows if x.parameter == "fonts.families").requested == mac_fonts
    assert "Noto Sans Gunjala Gondi" in fonts("27.2")[1] and "Noto Sans Canadian Aboriginal" not in fonts("27.2")[1]
    assert "Noto Sans Gunjala Gondi" not in fonts("15.7")[1]  # an older macOS: the captured families only

    # Safari's frozen user agent (10.15.7, or no version): a Safari 26+ takes the families every such macOS
    # has, Al Bayan among them (Safari 27.2 draws it by name on macOS 27.2), not 26's own Canadian Aboriginal; an older
    # Safari none
    def safari(version):
        mac = {("browser", "version"): version, ("fonts", "families"): mac_fonts}
        r = resolve(profile(), {"s1": doc("macos_safari_m1", mac)}, host(fonts=(*lib, "Al Bayan")))
        return set(r.env.fonts.families)

    assert {"Al Bayan", "Noto Sans Gunjala Gondi"} <= safari("27.2") and "Noto Sans Canadian Aboriginal" not in safari("27.2")
    assert "Al Bayan" not in safari("18.4") and "Noto Sans Gunjala Gondi" not in safari("18.4")
    rules = emulation.coretext_name_rules()  # local() by CoreText's names
    assert ('<test name="postscriptname"><string>SignPainter-HouseScriptSemibold</string></test><edit name="fullname" '
            'mode="append_last"><string>SignPainter-HouseScript Semibold</string></edit>') in rules  # fmt: skip
    assert "<string>STIX Two Text Regular</string>" in rules


def test_a_cameras_modes_from_the_capture():
    """Capture page 6 (capabilities.camera_modes): a Mac Chrome camera, an iPhone 18 Pro Max and a
    Samsung A37: the default mode, the ladder's own modes, the largest size where none reaches it."""
    from lds.devicelab.resolve import camera_modes

    def ladder(*modes, resize="none"):
        return [{"settings": {"width": w, "height": h, "frameRate": f, **({"resizeMode": resize} if resize else {})}}
                for w, h, f in modes]  # fmt: skip

    mac = {"main": {"label": "Камера MacBook\u00a0Air (0000:0001)",
                    "settings": {"width": 1280, "height": 720, "frameRate": 30, "resizeMode": "none"},
                    "capabilities": {"width": {"max": 1920}, "height": {"max": 1920}, "frameRate": {"max": 30}},
                    "ladder": ladder((640, 480, 30), (1280, 720, 30), (1920, 1080, 30), (1760, 1328, 30),
                                     (1080, 1920, 30))},
           "cameras": [{"label": "Камера MacBook\u00a0Air (0000:0001)", "same_as_main": True}]}  # fmt: skip
    assert camera_modes(mac, "macos") == {"Камера MacBook\u00a0Air (0000:0001)": {"modes": [
        [1280, 720, 30], [640, 480, 30], [1920, 1080, 30], [1760, 1328, 30], [1080, 1920, 30]]}}  # fmt: skip
    iphone = {"main": {"label": "Přední ultraširokoúhlý fotoaparát",
                       "settings": {"width": 720, "height": 1280, "frameRate": 30, "whiteBalanceMode": "continuous"},
                       "capabilities": {"width": {"max": 4032}, "height": {"max": 4032}, "frameRate": {"max": 60},
                                        "zoom": {"max": 10, "min": 1}, "whiteBalanceMode": ["manual", "continuous"]},
                       "ladder": ladder((480, 640, 60), (720, 1280, 30), (2160, 3840, 30), resize=None)},
              "cameras": [{"label": "Zadní trojný fotoaparát", "settings": {"width": 640, "height": 480,
                           "frameRate": 30, "torch": False}, "capabilities": {"width": {"max": 4032},
                           "height": {"max": 3024}, "frameRate": {"max": 60}, "zoom": {"max": 10, "min": 0.5}}}]}
    got = camera_modes(iphone, "ios")
    assert got["Přední ultraširokoúhlý fotoaparát"] == {  # the sensor's landscape modes, given portrait (0062)
        "rotated": True, "modes": [[1280, 720, 30], [640, 480, 60], [3840, 2160, 30], [4032, 4032, 30]], "zoom": 10.0,
        "white_balance": ["manual", "continuous"]}  # fmt: skip
    # its top rate a mode of its own: the default stays 30 fps (P5)
    assert got["Zadní trojný fotoaparát"] == {"modes": [[640, 480, 30], [4032, 3024, 30], [640, 480, 60]],
                                              "zoom": 10.0, "torch": True}  # fmt: skip
    a37 = {"main": {"label": "camera 1, facing front", "settings": {"width": 720, "height": 1280, "frameRate": 30},
                    "capabilities": {"width": {"max": 4000}, "height": {"max": 3000}, "frameRate": {"max": 30}},
                    "ladder": ladder((640, 480, 30), (1280, 720, 30), (3840, 2160, 30)) + ladder(
                        (320, 240, 30), resize="crop-and-scale")}}  # fmt: skip
    assert camera_modes(a37, "android")["camera 1, facing front"]["modes"] == [  # a scaled mode is not the camera's
        [720, 1280, 30], [640, 480, 30], [1280, 720, 30], [3840, 2160, 30], [4000, 3000, 30]]
    assert camera_modes(None) == {} and camera_modes({"main": {"label": "x"}}) == {}


def test_the_scripts_a_capture_draws_get_hidden_fallback_fonts():
    """A desktop's family list is a candidate probe (complete false): the scripts it draws through fallback fonts the
    list does not name (this host's capture: DejaVu listed, Devanagari through Noto) get an installed font each,
    accepted for fallback only and hidden under its own name (patch 0037); without the patch nothing is added."""
    import dataclasses

    from lds.devicelab import fonts
    from lds.runtime.browser import emulation

    text = (
        "Noto Sans Devanagari\tFalse\t20 900-97f 25cc\nDejaVu Sans\tFalse\t20-7e 391-3c9 410-44f\n"
        "Noto Color Emoji\tTrue\t20 1f600-1f64f\nNoto Serif Thai\tFalse\te01-e3a\nNoto Sans Thai\tFalse\te01-e5b\n"
    )
    scripts = fonts.script_families(text)
    assert scripts["devanagari"] == ["Noto Sans Devanagari"] and scripts["thai"] == ["Noto Sans Thai", "Noto Serif Thai"]
    assert scripts["emoji_color"] == ["Noto Color Emoji"] and scripts["latin"] == ["DejaVu Sans"]
    cov = {"latin": True, "devanagari": True, "thai": False, "emoji": "color"}
    d = doc("windows_chrome_nvidia", {("fonts", "families"): ["DejaVu Sans"], ("fonts", "coverage"): cov})
    base = host(fonts=("DejaVu Sans", "Noto Sans Devanagari", "Noto Color Emoji", "Noto Sans Thai"),
                features=[*STOCK, "hidden_substitutes", "hidden_substitutes_listed"])  # fmt: skip
    # a Windows device on this Linux host: the library's fonts alone (its scripts), none of this host's
    r = resolve(profile(), {"s1": d}, dataclasses.replace(base, library_scripts=scripts))
    assert r.env.fonts.families == ["DejaVu Sans"] and r.env.fonts.fallback == ["Noto Color Emoji", "Noto Sans Devanagari"]
    assert r.env.fonts.library_only
    host_only = dataclasses.replace(base, script_fonts=scripts, library_scripts={})
    assert resolve(profile(), {"s1": d}, host_only).env.fonts.fallback == []  # this host's fonts never fall back
    conf = emulation.fontconfig_conf(r.env.fonts.families, None, r.env.fonts.aliases, fallback=r.env.fonts.fallback)
    for f in r.env.fonts.fallback:  # accepted, and a request by its own name finds no family
        assert f"<pattern><patelt name=\"family\"><string>{f}</string>" in conf
        assert f"<string>{f}</string></test><edit name=\"family\" mode=\"assign\"" in conf
    old = dataclasses.replace(base, library_scripts=scripts, build={**base.build, "features": list(STOCK)})
    assert resolve(profile(), {"s1": d}, old).env.fonts.fallback == []
    # a fallback draws no script the capture lacks where another family can: a Mac's STSong draws Tibetan and Han,
    # Kailasa Tibetan alone (a device without Han gained it through STSong)
    mac = fonts.script_families(text + "STSong\tFalse\t20 f40-f6c 4e00-9fff\nKailasa\tFalse\t20 f40-f6c\n")
    assert mac["tibetan"] == ["STSong", "Kailasa"]
    d = doc("windows_chrome_nvidia", {("fonts", "families"): ["DejaVu Sans"],
                                      ("fonts", "coverage"): {**cov, "tibetan": True, "han": False}})  # fmt: skip
    r = resolve(profile(), {"s1": d}, dataclasses.replace(base, library_scripts=mac))
    assert "Kailasa" in r.env.fonts.fallback and "STSong" not in r.env.fonts.fallback, r.env.fonts.fallback


def test_the_script_letters_are_the_probes():
    """lds.devicelab.fonts.SCRIPTS is the capture page's table (capture/src/core/collect/fonts.ts)."""
    import re

    from lds.devicelab import fonts

    ts = (Path(__file__).resolve().parents[2] / "capture/src/core/collect/fonts.ts").read_text(encoding="utf-8")
    table = ts.split("export const SCRIPTS: Record<string, string> = {", 1)[1].split("}", 1)[0]
    assert dict(re.findall(r"(\w+): '([^']+)'", table)) == fonts.SCRIPTS
    assert "render('\\u{1F600}', 'sans-serif')" in ts and fonts.EMOJI == "\U0001f600"


def test_a_value_the_capture_lacks_says_why_and_whether_a_new_capture_would_help():
    """The capture records why a value is missing (status, note): no such API in the device's browser needs no new
    capture; a permission it needed is named; a value of the wrong type still counts as not captured."""
    base = doc("android_chrome").model_dump(mode="json")
    keep = [o for o in base["observations"] if (o["category"], o["name"]) not in
            {("display", "screen_label"), ("display", "screen_internal"), ("cpu", "device_memory_gb")}]  # fmt: skip
    extra = [
        {"category": "display", "name": "screen_label", "value": None, "status": "unsupported",
         "note": "not exposed by this browser", "source": "s", "method": "api"},
        {"category": "display", "name": "screen_internal", "value": None, "status": "unavailable",
         "note": "needs the window-management permission, granted before the capture", "source": "s", "method": "api"},
        {"category": "cpu", "name": "device_memory_gb", "value": None, "status": "unavailable",
         "note": "not exposed by this browser", "source": "s", "method": "api"},
    ]  # fmt: skip
    lacking = DeviceSnapshotDoc.model_validate({**base, "observations": keep + extra})
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": lacking}, host())
    why = {x.parameter: x.reason for x in r.rows}
    assert why["display.screen_label"] == "the device's browser does not expose it: nothing to capture"
    assert why["cpu.device_memory_gb"] == "the device's browser does not expose it: nothing to capture"
    assert why["display.screen_internal"] == (
        "not captured on the device: needs the window-management permission, granted before the capture"
    )


def test_a_device_hello_without_trust_anchor_ids_turns_them_off():
    """s7: Brave 158 (its UA and collector family are Chrome's) and Samsung Internet 29/30 send 16 extensions, no
    0xca34: the captured ClientHello decides; without one, what names Brave or Samsung Internet: a brand list, or in a
    Brave capture of collector 1.0.0 (no brand list) its farbled WebGL vendor or the device's
    description. The browser.tls_trust_anchor_ids row states the decision and its evidence."""
    from lds.devicelab.resolve import TLS_TAI
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    def env_of(*extra, description=""):
        d = json.loads((FIXTURES / "android_chrome.json").read_text())
        d["device"]["description"] = description
        drop = {"tls_hello", "ua_data", *(n for _c, n, _v in extra)}
        d["observations"] = [o for o in d["observations"] if o["name"] not in drop]
        d["observations"] += [{"category": c, "name": n, "value": v, "status": "available", "source": "",
                               "method": "measurement", "note": ""} for c, n, v in extra]  # fmt: skip
        r = resolve(profile(), {"s1": DeviceSnapshotDoc.model_validate(d)}, host())
        return r.env, rows(r)

    brave = [{"brand": "Chromium", "version": "158"}, {"brand": "Brave", "version": "158"}]
    for extra, on, source, evidence in (
        ((("browser", "tls_hello", {"ja4": "t13d1516h2_8daaf6152771_806a8c22fdea", "extensions": [60138, 43, 10, 65281, 0, 65037, 16, 23, 13, 35]}),), False, False, "ClientHello has no"),
        ((("browser", "tls_hello", {"ja4": "t13d1517h2_8daaf6152771_cb7bf5808d99", "extensions": [43, 10, 51764, 0, 16]}),), True, True, "ClientHello carries"),  # Chrome 158's
        ((("platform", "ua_data", {"brands": brave, "mobile": True, "platform": "Android"}),), False, None, "brand list names Brave"),  # no hello
        ((("gpu", "webgl.unmasked_vendor", "Brave"),), False, None, "WebGL vendor names Brave"),  # collector 1.0.0
        ((), True, None, "nothing in the capture names"),
    ):
        env, by = env_of(*extra)
        assert emulation.trust_anchor_ids(BrowserEnvironmentConfig.model_validate(env.model_dump())) is on, extra
        row = by[TLS_TAI]
        assert (row.plan, row.source, row.requested) == ("APPLY", source, on) and evidence in row.reason, row
    env, by = env_of(description="Brave 157.0.0.0")  # collector 1.0.0: the WebGL vendor unmasked, the user's words
    assert env.tls_trust_anchor_ids is False and "user-declared description names Brave" in by[TLS_TAI].reason
    assert env_of(description="Bravery test")[0].tls_trust_anchor_ids is None  # a whole word only


def test_a_profiles_own_locale_is_its_systems_language():
    """A profile saved with its own language and locale (follow_exit off) is that system's:
    Chrome's Intl locale, and a Windows PC's speech pack (a Mac's voice list) named as there with its voice first, as an
    exit in that country gives them; without a locale the capture's stay (Chrome's languages alone change nothing
    else)."""
    d = doc("windows_chrome_nvidia")
    de = {"browser": {"follow_exit": False, "timezone": "Europe/Berlin", "languages": ["de-DE", "de", "en-US", "en"],
                      "locale": "de"}}  # fmt: skip
    r = resolve(profile(configuration_settings=de), {"s1": d}, host(features=[*STOCK, "locale", "speech_voices"]))
    assert r.env.locale == "de" and r.env.languages == ["de-DE", "de", "en-US", "en"]
    voices = [v.name for v in r.env.speech_voices or []]
    assert voices[0] == "Microsoft Hedda - German (Germany)" and "Microsoft David - English (United States)" not in voices
    assert rows(r)["capabilities.speech_voices"].requested[0]["name"] == voices[0]
    own = {"browser": {**de["browser"], "locale": None}}
    r = resolve(profile(configuration_settings=own), {"s1": d}, host(features=[*STOCK, "locale", "speech_voices"]))
    assert r.env.locale == "en-US" and r.env.speech_voices[0].name == "Microsoft David - English (United States)"


def test_a_mac_identitys_set_has_coretexts_hidden_faces_where_the_build_draws_them():
    """Patch 0122 (feature coretext_hidden): CoreText draws text after the system font in hidden faces
    (.SF Hebrew, .ThonburiUI...) and Hebrew after a script face in .Arial Hebrew Desk Interface; where the user imported
    their Mac's files a Mac Chrome identity's set has them (no page can name them: the build refuses a dot), not
    .SF NS (the set's "System Font"), not uncompared in fonts.families, and none without the build's patch."""
    mac_fonts = ["Helvetica", "Times", "Apple Chancery"]
    lib = (*mac_fonts, ".SF Hebrew", ".Arial Hebrew Desk Interface", ".ThonburiUI", ".SF NS", ".Aqua Kana", "System Font")
    mac = {("platform", "os_family"): "macos", ("fonts", "families"): mac_fonts}
    feats = [*STOCK, "coretext_cascade"]
    r = resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib, features=[*feats, "coretext_hidden"]))
    families = set(r.env.fonts.families)
    assert {".SF Hebrew", ".Arial Hebrew Desk Interface", ".ThonburiUI"} <= families
    assert ".SF NS" not in families and ".Aqua Kana" not in families
    row = next(x for x in r.rows if x.parameter == "fonts.families")
    assert not {f for f in row.requested if f.startswith(".")}
    old = resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib, features=feats))
    assert not {f for f in old.env.fonts.families if f.startswith(".")}
    # no page finds them (the build refuses a dot): a probe and queryLocalFonts that see the rest of the set match
    from lds.diagnostics.service import _fonts_match

    seen = [f for f in r.env.fonts.families if not f.startswith(".")]
    for method in ("probe", "local_font_access"):
        probe = {"method": method, "candidates": r.env.fonts.families}
        assert _fonts_match(r.env, {"fonts": probe})(seen, None) is True, method


def test_pingfang_ui_tc_and_hk_join_a_mac_identitys_set_only_with_webkit_0105_or_chromium_0133():
    """Safari 27.2 draws a traditional Chinese content language's Han in .PingFang UI TC's Text face
    (WebKit 0105, coretext_cjk_language), so a Mac Safari identity's set has TC and HK with SC; a Chrome identity's has
    SC only (Chrome takes no other region; in a set they would be fontconfig's fallback for Ext B too)."""
    mac_fonts = ["Helvetica", "Times"]
    ui = (".PingFang UI SC", ".PingFang UI TC", ".PingFang UI HK")
    lib = {*mac_fonts, ".SF Hebrew", *ui}

    def safari(features):
        build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": STOCK}
        h = HostInfo("linux", build, True, set(lib), None, library_families=set(lib), webkit=True,
                     webkit_features=frozenset(features))  # fmt: skip
        mac = {("browser", "version"): "27.2", ("fonts", "families"): mac_fonts}
        return set(resolve(profile(), {"s1": doc("macos_safari_m1", mac)}, h).env.fonts.families)

    base = {"coretext_text", "coretext_hidden", "coretext_pingfang_ui"}
    assert set(ui) <= safari({*base, "coretext_cjk_language"})
    # Safari's ui-rounded and ui-monospace faces join a Mac Safari identity's set, not Chrome's
    lib.update({".SF NS Rounded", ".SF NS Mono"})
    assert {".SF NS Rounded", ".SF NS Mono"} <= safari(base)
    assert ".PingFang UI SC" in safari(base) and not {".PingFang UI TC", ".PingFang UI HK"} & safari(base)
    mac = {("platform", "os_family"): "macos", ("fonts", "families"): mac_fonts}
    feats = [*STOCK, "coretext_cascade", "coretext_hidden", "coretext_pingfang_ui", "coretext_han_language"]
    chrome = set(resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib, features=feats)).env.fonts.families)
    assert ".PingFang UI SC" in chrome and not {".PingFang UI TC", ".PingFang UI HK"} & chrome
    # Chromium 0133 draws what SC lacks (Ext B ...) in TC's, else HK's face, as Chrome 158 on macOS
    feats.append("coretext_pingfang_regions")
    chrome = set(resolve(profile(), {"s1": doc("windows_chrome_nvidia", mac)}, host(fonts=lib, features=feats)).env.fonts.families)
    assert set(ui) <= chrome and not {".SF NS Rounded", ".SF NS Mono"} & chrome


def test_an_iphones_set_has_the_hidden_and_cascade_faces_of_a_macs_files():
    """iOS draws ui-serif, Arabic after system-ui, Mongolian and Ethiopic in the faces a Mac has: with the user's
    own Mac files an iPhone Safari session has them, no page can name them, and Ethiopic is Kefa III's, not that of
    another installed family of the script. A Chromium session's set stays without them."""
    named = {"Helvetica", "Times"}
    hidden = {".New York", ".SF Arabic", ".SF NS Rounded", ".SF NS Mono", ".PingFang UI SC"}
    cascade = {"Kefa III", "Noto Sans Mongolian", "Noto Sans Yi"}
    lib = {*named, *hidden, *cascade, "Noto Sans Ethiopic"}
    features = {"coretext_text", "coretext_hidden", "coretext_pingfang_ui", "coretext_ios"}

    def fonts(features):
        build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": STOCK}
        h = HostInfo("linux", build, True, set(lib), None, library_families=set(lib), webkit=True,
                     library_scripts={"ethiopic": ["Noto Sans Ethiopic", "Kefa III"]},
                     webkit_features=frozenset(features))  # fmt: skip
        phone = {("browser", "version"): "27.2", ("platform", "os_family"): "ios", ("platform", "mobile"): True,
                 ("fonts", "families"): sorted(named), ("fonts", "coverage"): {"ethiopic": True}}  # fmt: skip
        return resolve(profile(), {"s1": doc("macos_safari_m1", phone)}, h).env.fonts

    drawn = fonts(features)
    assert hidden <= set(drawn.families) and not cascade & set(drawn.families), drawn
    assert set(drawn.fallback) == cascade, drawn
    without = fonts(features - {"coretext_ios"})
    assert not hidden & set(without.families) and set(without.fallback) == {"Noto Sans Ethiopic"}, without


def test_a_macs_safari_finds_system_font_by_name_only_with_a_webkit_that_falls_back_as_safari():
    """WebKit 0099: Safari 27.2 finds "System Font", SF's own family, by name, with Helvetica's fallback.
    A Mac Safari identity's set shows the library's "System Font" only where the prefix has 0099
    (coretext_system_font_family): with system-ui's cascade as its fallback it stayed hidden; no capture's probe names
    it, so the families row leaves it out."""
    lib = {"Helvetica", "Times", "System Font"}

    def safari(features):
        build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": STOCK}
        h = HostInfo("linux", build, True, set(lib), None, library_families=set(lib), webkit=True,
                     webkit_features=frozenset(features))  # fmt: skip
        mac = {("browser", "version"): "27.2", ("fonts", "families"): ["Helvetica", "Times"]}
        r = resolve(profile(), {"s1": doc("macos_safari_m1", mac)}, h)
        return r, set(r.env.fonts.families)

    r, fams = safari({"coretext_text", "coretext_system_font_family"})
    assert "System Font" in fams and "System Font" not in next(x for x in r.rows if x.parameter == "fonts.families").requested
    assert "System Font" not in safari({"coretext_text"})[1]


def test_a_font_list_leaves_out_names_that_work():
    """queryLocalFonts() lists a Mac's 178 families without Courier and Times, a PC's without Segoe UI Semibold, though
    pages use them: the set has the names, and the session's list leaves out what the device's does (patch 0197)."""
    from lds.runtime.browser import emulation

    lib = ("Courier", "Geneva", "Helvetica", "Rockwell", "STIXGeneral", "Times", "Verdana")

    def mac(method, families, by_name=None):
        d = json.loads((FIXTURES / "windows_chrome_nvidia.json").read_text())
        values = {("platform", "os_family"): "macos", ("platform", "os_version"): "26.7.3",
                  ("fonts", "families"): families, ("fonts", "method"): method,
                  ("fonts", "complete"): method != "probe"}  # fmt: skip
        for o in d["observations"]:
            o["value"] = values.get((o["category"], o["name"]), o["value"])
        if by_name is not None:
            of = next(o for o in d["observations"] if o["category"] == "fonts" and o["name"] == "families")
            d["observations"].append({**of, "name": "by_name", "value": by_name})
        return resolve(profile(), {"s1": DeviceSnapshotDoc.model_validate(d)}, host(fonts=lib))

    r = mac("local_font_access", ["Geneva", "Helvetica", "Rockwell"])
    fonts = r.env.fonts
    assert {"Courier", "Times", "STIXGeneral", "Rockwell"} <= set(fonts.families) and "Verdana" not in fonts.families
    assert fonts.unlisted == ["Courier", "STIXGeneral", "Times"] == emulation.unlisted_families(r.env)
    assert rows(r)["fonts.families"].requested == ["Geneva", "Helvetica", "Rockwell"]
    assert "fonts.by_name" not in rows(r)
    # collector 1.20.0 probes the names beside the list: that probe decides, not the OS's rule
    r = mac("local_font_access", ["Geneva", "Helvetica"], ["Geneva", "Helvetica", "Times", "Verdana"])
    assert r.env.fonts.families == ["Geneva", "Helvetica", "Times", "Verdana"]
    assert r.env.fonts.unlisted == ["Times", "Verdana"]
    assert rows(r)["fonts.by_name"].requested == ["Geneva", "Helvetica", "Times", "Verdana"]
    # a probe is the names already; the list then follows the OS's rule
    r = mac("probe", ["Courier", "Geneva"])
    assert r.env.fonts.unlisted is None and r.env.fonts.families == ["Courier", "Geneva"]
    env = r.env.model_copy(update={"user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/159.0.0.0"})
    assert emulation.unlisted_families(env) == ["Courier"]
    rules = emulation.fontconfig_conf(["Courier", "Geneva"], None, unlisted=["Courier"])
    assert rules.count("LDS font list") == 1 and "<string>Courier</string></test><edit" in rules


def test_usable_names_per_system():
    from lds.services.font_presets import usable_names

    assert usable_names("macos", "27.3.0", ["Geneva"]) == sorted(
        ["Geneva", "Courier", "Hiragino Kaku Gothic ProN", "Kefa", "Noto Sans Adlam", "Noto Sans Armenian",
         "Noto Sans Myanmar", "Rockwell", "STIXGeneral", "Times"])  # fmt: skip
    windows = usable_names("windows", "19.0.0", ["Arial", "Segoe UI"])
    assert {"Arial Black", "Segoe UI Light", "Segoe UI Semibold", "Helvetica", "Times", "Courier"} <= set(windows)
    assert "Courier New" in usable_names("linux", None, ["Liberation Mono"])
    assert usable_names("linux", None, ["DejaVu Sans"]) == ["DejaVu Sans"]
    assert usable_names("android", "17", ["Roboto"]) == ["Roboto"]
