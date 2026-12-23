"""Per-dimension choices of a lab profile: the device's, a saved device of the profile's own platform,
custom values or this host's own (only where the host runs the profile's platform), and the platform rule."""

import json
from pathlib import Path

import pytest

from lds.devicelab import engines
from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.devicelab.validator import stored_os, validate_profile
from lds.runtime import webkit
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
STOCK = ["user_agent", "client_hints", "ch_build_grease", "platform", "hardware_concurrency", "device_memory",
         "color_depth", "timezone", "screen", "viewport", "webgl_identity"]
CLASS = ["raster_arch", "raster_vendor", "libm_bionic", "audio_arch", "default_nan", "font_platform"]


def doc(name, changes=None):
    d = json.loads((FIXTURES / f"{name}.json").read_text())
    for (cat, obs_name), value in (changes or {}).items():
        next(o for o in d["observations"] if o["category"] == cat and o["name"] == obs_name)["value"] = value
    return DeviceSnapshotDoc.model_validate(d)


def host(os_name="linux", features=STOCK, webkit_features=frozenset()):
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": list(features)}
    fonts = {"DejaVu Sans", "Arial", "Verdana"}  # the library's too (a device of another OS takes the library's)
    return HostInfo(os_name, build, True, fonts, chromium_fontconfig=True, library_families=fonts,
                    webkit_features=frozenset(webkit_features))  # fmt: skip


def profile(source="s1", **cfg):
    return LabProfileCreate(name="p", source_snapshot_id=source,
                            configuration_settings={"webgl": {"identity": "device"}, **cfg})  # fmt: skip


def rows(r):
    return {x.parameter: x for x in r.rows}


def errors(r):
    return {i.code: i for i in r.issues if i.severity == "error"}


WIN, LINUX, ANDROID, MAC = "windows_chrome_nvidia", "capture-host", "android_chrome", "macos_safari_m1"


def test_defaults_keep_todays_profile():
    """A profile saved before per-dimension choices reads as the device's values everywhere: nothing new in its env or plan."""
    r = resolve(profile(), {"s1": doc(WIN)}, host())
    env = r.env
    assert env.host_classes == [] and env.font_render == "portable" and env.noise_surfaces is None
    assert env.audio_input == "file" and env.raster_arch is None and env.audio_arch is None
    assert r.platform == "windows" and not r.host_choices and "cpu.class" not in rows(r)
    assert rows(r)["audio.input"].requested == "file" and not errors(r)


def test_display_source():
    snaps = {"s1": doc(WIN), "s2": doc(WIN, {("display", "screen_width"): 2560})}
    saved = resolve(profile(sources={"display": "s2"}), snaps, host())
    assert saved.env.screen.width == 2560 and saved.sources["display"] == "s2"
    custom = resolve(profile(display={"source": "custom", "screen": {"width": 1280, "height": 800}}), snaps, host())
    assert custom.env.screen.width == 1280 and rows(custom)["display.screen"].reason == "overridden in the profile"
    # this host's own screen: only a profile of this host's platform (Linux here)
    own = resolve(profile(display={"source": "host"}), {"s1": doc(LINUX)}, host())
    assert own.env.screen is None and own.env.viewport is None and not errors(own)
    assert rows(own)["display.source"].plan == "INFO" and "this host's own" in rows(own)["display.source"].reason
    other = resolve(profile(display={"source": "host"}), snaps, host())
    assert errors(other)["host_platform"].parameter == "configuration_settings.display.source"


def test_gpu_strings():
    other = doc(ANDROID, {("gpu", "webgl.unmasked_renderer"): "Mali-G715"})
    r = resolve(profile(sources={"gpu": "s2"}), {"s1": doc(ANDROID), "s2": other}, host())
    assert r.env.webgl_identity.unmasked_renderer == "Mali-G715" and not errors(r)
    # an Android profile must not get an Apple GPU (the project's example) nor this host's strings or bucket
    mac = resolve(profile(sources={"gpu": "s2"}), {"s1": doc(ANDROID), "s2": doc(MAC)}, host())
    bad = errors(mac)["foreign_platform"]
    assert bad.parameter == "configuration_settings.sources.gpu" and "macos device; a android profile" in bad.message
    r = resolve(profile(webgl={"identity": "host"}), {"s1": doc(ANDROID)}, host())
    assert errors(r)["host_platform"].parameter == "configuration_settings.webgl.identity"
    # masked is the profile's OS's bucket: Android's phone GPU on this Linux host, never this host's
    from lds.runtime.browser import gpu

    r = resolve(profile(webgl={"identity": "masked"}), {"s1": doc(ANDROID)}, host())
    row = rows(r)["gpu.webgl.unmasked_renderer"]  # the launch's gpu.resolve applies the same bucket
    assert (row.plan, row.requested) == ("APPLY", gpu.table()["android"]["strings"][1]) and not errors(r)
    assert not errors(resolve(profile(webgl={"identity": "host"}), {"s1": doc(LINUX)}, host()))
    # its limits are the lower of the device's and the bucket's, as the launch's gpu.lower: the Pixel 9a's 7 draw
    # buffers under this phone's 8, the bucket named; auto (the device's strings) keeps the device's 8
    caps = [*STOCK, "webgl_caps", "webgl_caps_angle"]
    for mode, want in (("masked", 7), ("auto", 8)):
        row = rows(resolve(profile(webgl={"identity": mode}), {"s1": doc(ANDROID)}, host(features=caps)))[
            "gpu.webgl.limits.MAX_DRAW_BUFFERS"]  # fmt: skip
        assert (row.plan, row.source, row.requested) == ("APPLY", 8, want), mode
        assert ("Pixel 9a) bucket's under masked (the device's 8)" in row.reason) == (mode == "masked"), row.reason


def test_cpu_class_device_explicit_and_saved(x86_host, monkeypatch):
    # an AVX-512 PC (x64-ml4 runs on it), whatever CPU runs the test
    avx512 = frozenset({*emulation.host_cpu_flags(), *emulation.RASTER_CPU["x64-ml4"]})  # x86_host's, with AVX-512
    monkeypatch.setattr(emulation, "host_cpu_flags", lambda: avx512)
    snaps = {"s1": doc(WIN)}
    device = resolve(profile(), snaps, host(features=STOCK + CLASS))
    assert device.env.raster_arch is None and device.env.default_nan == "x86"  # the identity's, as before
    ml4 = resolve(profile(cpu={"cpu_class": "x64-ml4"}), snaps, host(features=STOCK + CLASS))
    env = ml4.env
    assert (env.raster_arch, env.audio_arch, env.default_nan) == ("x64-ml4", "x64-avx", "x86")
    assert rows(ml4)["cpu.class"].requested == "x64-ml4" and "x64-ml4 class" in rows(ml4)["render.canvas_cpu"].reason
    # a class of another platform: refused
    for source, cls in ((WIN, "arm64-apple"), (ANDROID, "x64-ml3"), (MAC, "arm64"), (ANDROID, "arm64-apple")):
        r = resolve(profile(cpu={"cpu_class": cls}), {"s1": doc(source)}, host())
        assert errors(r)["cpu_class_platform"].parameter == "configuration_settings.cpu.cpu_class", (source, cls)
    apple = resolve(profile(cpu={"cpu_class": "arm64-apple"}), {"s1": doc(MAC)}, host(features=STOCK + CLASS))
    assert (apple.env.raster_arch, apple.env.audio_arch, apple.env.default_nan) == ("arm64", "arm64-apple", "arm")
    # a saved Windows on Arm laptop's class under this x86 PC's identity: its architecture and its own captures
    arm = doc(WIN, {("platform", "architecture"): "arm", ("cpu", "nan_sign"): 127})
    r = resolve(profile(sources={"cpu": "s2"}), {"s1": doc(WIN), "s2": arm}, host(features=STOCK + CLASS))
    assert (r.env.raster_arch, r.env.audio_arch, r.env.default_nan) == ("arm64", "arm64", "arm")
    assert rows(r)["cpu.nan_sign"].source == 127 and not errors(r)


def desktop_tablet(changes=None):
    return doc(ANDROID, {
        ("platform", "os_family"): "linux",
        ("platform", "user_agent"): "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/150.0.0.0 Safari/537.36",
        ("platform", "architecture"): "x86",
        ("platform", "bitness"): "64",
        ("platform", "mobile"): False,
        ("platform", "model"): "",
        ("platform", "os_version"): "",
        ("platform", "form_factors"): ["Desktop"],
        ("gpu", "webgl.unmasked_renderer"): "Adreno (TM) 640",
        ("cpu", "libm_trig"): "a" * 64,
        **(changes or {}),
    })


def test_android_desktop_site_keeps_linux_hints_and_arm_code_paths(x86_host):
    h = host(features=STOCK + CLASS)
    snapshots = {"s1": desktop_tablet()}
    assert validate_profile(profile(), snapshots, h).status != "INVALID"
    r = resolve(profile(), snapshots, h)
    env = r.env
    assert "X11; Linux x86_64" in env.user_agent and env.platform == "Linux armv81"
    ch = env.client_hints
    assert (ch.platform, ch.architecture, ch.bitness, ch.mobile) == ("Linux", "x86", "64", False)
    assert env.webgl_identity.unmasked_renderer == "Adreno (TM) 640"
    flags = emulation.native_flags(env, frozenset(h.features))
    assert {"--lds-raster-arch=arm64", "--lds-audio-arch=arm64", "--lds-arm-default-nan", "--lds-libm=bionic"} <= set(flags)
    assert rows(r)["cpu.libm_trig"].plan == "UNSUPPORTED" and "earlier Chromium" in rows(r)["cpu.libm_trig"].reason
    assert rows(r)["audio.offline_render_hash"].plan == "APPLY"


def test_android_desktop_site_uses_the_captured_browsers_android_icu():
    snapshots = {"s1": desktop_tablet(), "s2": doc(LINUX)}
    h = host(features=[*STOCK, "icu_android"])
    r = resolve(profile(), snapshots, h)
    assert "--lds-icu-data=android" in emulation.native_flags(r.env, h.features)
    intl = rows(r)["capabilities.intl"]
    assert intl.plan == "APPLY" and intl.requested == snapshots["s1"].value("capabilities", "intl")
    older = resolve(profile(), snapshots, host())
    assert rows(older)["capabilities.intl"].plan == "UNSUPPORTED"
    linux = resolve(profile(sources={"capabilities": "s2"}), snapshots, h)
    assert linux.env.icu_data is None


def test_android_desktop_site_does_not_excuse_x86_profiles():
    tablet = desktop_tablet()
    declared = desktop_tablet()
    declared.obs("platform", "navigator_platform").status = "user_declared"
    for cfg, snapshot in [
        ({"cpu": {"cpu_class": "x64-ml3"}}, tablet),
        ({"sources": {"cpu": "s2"}}, tablet),
        ({"sources": {"platform": "s2"}}, tablet),
        ({}, desktop_tablet({("platform", "navigator_platform"): "Linux x86_64"})),
        ({}, desktop_tablet({("browser", "max_touch_points"): 0})),
        ({}, desktop_tablet({("cpu", "nan_sign"): 255})),
        ({}, declared),
    ]:
        rep = validate_profile(profile(**cfg), {"s1": snapshot, "s2": doc(LINUX)}, host())
        issue = next(i for i in rep.issues if i.code == "gpu_cpu_mismatch")
        assert rep.status == "INVALID" and issue.severity == "error" and "x86 CPU" in issue.message


def test_cpu_class_host_and_surface_host_leave_switches_out(x86_host):
    feats = STOCK + CLASS
    r = resolve(profile(cpu={"cpu_class": "host"}), {"s1": doc(LINUX)}, host(features=feats))
    assert r.env.host_classes == ["audio", "libm", "nan", "raster"] and not errors(r)
    for p in ("render.canvas_cpu", "cpu.nan_sign", "audio.offline_render_hash"):
        assert rows(r)[p].plan == "INFO" and "leaves the CPU class to this host" in rows(r)[p].reason, p
    flags = emulation.native_flags(r.env, frozenset(feats))
    assert not [f for f in flags if f.split("=")[0] in ("--lds-raster-arch", "--lds-raster-vendor", "--lds-libm",
                                                        "--lds-audio-arch", "--lds-arm-default-nan")], flags  # fmt: skip
    # a class still sets them; the canvas surface's host drops only the raster ones
    canvas = resolve(profile(surfaces={"canvas": "host"}), {"s1": doc(LINUX)}, host(features=feats))
    flags = emulation.native_flags(canvas.env, frozenset(feats))
    assert canvas.env.host_classes == ["raster"] and not any(f.startswith("--lds-raster-arch") for f in flags)
    assert any(f.startswith("--lds-audio-arch") for f in flags)
    assert rows(canvas)["render.canvas_cpu"].plan == "INFO" and rows(canvas)["audio.offline_render_hash"].plan == "APPLY"
    # this host's class in another platform's profile: refused, as every host value
    r = resolve(profile(cpu={"cpu_class": "host"}, surfaces={"audio": "host"}), {"s1": doc(WIN)}, host())
    assert {i.parameter for i in r.issues if i.code == "host_platform"} == {
        "configuration_settings.cpu.cpu_class", "configuration_settings.surfaces.audio"}


def test_webgl_surface_host_keeps_swiftshaders_own_drawing():
    env = BrowserEnvironmentConfig(webgl="swiftshader", shader_precision="fp16", host_classes=["webgl"])
    feats = frozenset({"swiftshader_fp16", "swiftshader_render", "angle_precision_highp"})
    flags = emulation.swiftshader_flags(env, feats)
    assert not any(f.startswith(("--lds-swiftshader=fp16", "--lds-swiftshader-render")) for f in flags), flags
    assert "emulateDithering" not in " ".join(flags)
    assert any("fp16" in f for f in emulation.swiftshader_flags(env.model_copy(update={"host_classes": []}), feats))


def test_font_set_and_rendering():
    preset = resolve(profile(fonts={"source": "preset"}), {"s1": doc(WIN)}, host())
    fams = rows(preset)["fonts.families"]
    assert "Segoe UI" in preset.env.fonts.families and preset.env.fonts.aliases["Segoe UI"] == "Arial"  # its nearest
    # a family the set has no stand-in for stays missing: never the host's DejaVu Sans, nor its own Verdana
    assert "Bahnschrift" in rows(preset)["fonts.missing"].source and "Bahnschrift" not in preset.env.fonts.aliases
    assert "the platform's preset" in fams.reason and "fonts.complete" not in rows(preset)
    assert errors(resolve(profile(fonts={"source": "preset"}), {"s1": doc(WIN, {("platform", "os_family"): "other"})},
                          host()))["preset_platform"]  # fmt: skip
    saved = resolve(profile(sources={"fonts": "s2"}), {"s1": doc(WIN), "s2": doc(WIN, {("fonts", "families"): ["Arial"]})},
                    host())  # fmt: skip
    # Helvetica works by name on Windows; its stand-in here is not a listed family
    assert saved.env.fonts.families == ["Arial", "Helvetica"] and saved.env.fonts.unlisted == []
    own = resolve(profile(fonts={"source": "host", "rendering": "system"}), {"s1": doc(LINUX)}, host())
    assert own.env.fonts is None and rows(own)["fonts.families"].plan == "INFO" and not errors(own)
    # Linux's system stack is FreeType's own: no switch, NATIVE
    assert own.env.font_render == "system" and rows(own)["fonts.rendering"].mechanism == "NATIVE"
    # CoreText on a Mac: a build that declares font_render_system, else UNSUPPORTED and the portable stack stays
    mac = doc(WIN, {("platform", "os_family"): "macos"})
    without = resolve(profile(fonts={"rendering": "system"}), {"s1": mac}, host("macos", [*STOCK, "font_platform"]))
    row = rows(without)["fonts.rendering"]
    assert row.plan == "UNSUPPORTED" and "CoreText" in row.reason and without.env.font_render == "portable"
    feats = [*STOCK, "font_platform", "font_render_system"]
    sysmac = resolve(profile(fonts={"rendering": "system"}), {"s1": mac}, host("macos", feats))
    assert sysmac.env.font_render == "system" and rows(sysmac)["fonts.rendering"].mechanism == "NATIVE (LDS patch)"
    flags = emulation.native_flags(sysmac.env, frozenset(feats))
    assert "--lds-font-render=system" in flags and not any(f.startswith("--lds-font-platform") for f in flags)
    assert errors(resolve(profile(fonts={"rendering": "system"}), {"s1": doc(WIN)}, host()))["host_platform"]
    # DirectWrite (win-0033) draws no family under an alias: the set's substitutes are UNSUPPORTED in system text
    win = resolve(profile(fonts={"source": "preset", "rendering": "system"}), {"s1": doc(WIN)}, host("windows", feats))
    assert win.env.font_render == "system" and win.env.fonts.aliases
    ali = rows(win)["fonts.aliases"]
    assert ali.plan == "UNSUPPORTED" and set(ali.requested) == set(win.env.fonts.aliases) and "DirectWrite" in ali.reason
    portable = resolve(profile(fonts={"source": "preset"}), {"s1": doc(WIN)}, host("windows", feats))
    assert portable.env.fonts.aliases and "fonts.aliases" not in rows(portable)


def test_audio_output_and_input():
    snaps = {"s1": doc(WIN)}
    custom = resolve(profile(audio={"source": "custom", "sample_rate": 44100}), snaps, host())
    assert custom.env.audio_output.sample_rate == 44100
    saved = resolve(profile(sources={"audio": "s2"}), {**snaps, "s2": doc(WIN, {("audio", "sample_rate"): 96000})},
                    host())  # fmt: skip
    assert saved.env.audio_output.sample_rate == 96000
    own = resolve(profile(audio={"source": "host"}), {"s1": doc(LINUX)}, host())
    assert own.env.audio_output is None and rows(own)["audio.output"].plan == "INFO" and not errors(own)
    assert errors(resolve(profile(audio={"source": "host"}), snaps, host()))["host_platform"]
    none = resolve(profile(audio={"input": "none"}), snaps, host())
    assert none.env.audio_input == "none" and "no LDS microphone" in rows(none)["audio.input"].reason
    live = resolve(profile(audio={"input": "live"}), snaps, host())
    assert live.env.audio_input == "live" and rows(live)["audio.input"].source == "microphone"


def test_surfaces_noise_config_host():
    snaps, seed = {"s1": doc(WIN)}, "0" * 32
    some = profile(noise_seed=seed, surfaces={"canvas": "noise"})
    r = resolve(some, snaps, host(features=[*STOCK, "profile_noise"]))
    assert r.env.noise == "profile" and r.env.noise_surfaces == ["canvas"]
    assert errors(r)["noise_surfaces_unsupported"].parameter == "configuration_settings.surfaces"  # fail closed
    feats = [*STOCK, "profile_noise", "noise_surfaces"]
    r = resolve(some, snaps, host(features=feats))
    assert not errors(r) and "on canvas only" in rows(r)["fingerprint.noise"].reason
    assert "--lds-noise-surfaces=canvas" in emulation.native_flags(r.env, frozenset(feats))
    assert "profile noise on" not in rows(r)["audio.offline_render_hash"].reason  # audio is the class's: compared
    # noise everywhere but audio's config: every surface is said, the old noise mode follows
    every = resolve(profile(noise="profile", noise_seed=seed, surfaces={"audio": "config"}), snaps, host(features=feats))
    assert every.env.noise_surfaces == ["canvas", "webgl"]
    plain = resolve(profile(noise="profile", noise_seed=seed), snaps, host(features=[*STOCK, "profile_noise"]))
    assert plain.env.noise_surfaces is None and not errors(plain)  # as before: patch 0007 on every surface


def test_recommendations_follow_the_host(monkeypatch):
    mac = {"s1": doc(MAC)}
    on_mac = resolve(profile(), mac, host("macos"))
    recs = {(x["setting"], x["value"]) for x in on_mac.recommendations}
    assert on_mac.host_choices and {("fonts.source", "host"), ("fonts.rendering", "system"), ("webgl.backend", "gpu"),
                                    ("webgl.identity", "device")} <= recs  # fmt: skip
    no_gpu = host("macos")
    no_gpu.webgl_host = {"gpu.hardware": False}  # this build showed no hardware WebGL here: no host GPU to recommend
    assert "webgl.backend" not in {x["setting"] for x in resolve(profile(), mac, no_gpu).recommendations}
    monkeypatch.setattr(emulation, "ARM_HOST", True)  # an Apple Silicon Mac: the M1's own CPU class
    assert ("cpu.cpu_class", "host") in {(x["setting"], x["value"]) for x in resolve(profile(), mac, host("macos")).recommendations}
    x86 = resolve(profile(), {"s1": doc(WIN)}, host("macos"))  # an x86 identity on an ARM host: a warning
    warn = next(x for x in x86.recommendations if x["level"] == "warning")
    assert "x86_identity_on_arm_host" in warn["reason"] and "Linux or Windows" in warn["reason"]
    phone = resolve(profile(), {"s1": doc(ANDROID)}, host("macos"))
    assert not phone.host_choices and {("cpu.cpu_class", "device"), ("fonts.rendering", "portable")} <= {
        (x["setting"], x["value"]) for x in phone.recommendations}


def test_auto_gpu_strings_never_fall_back_to_this_hosts_bucket_on_another_platform():
    """auto without strings in the snapshot is masked, the bucket of the profile's OS: where that OS has none
    here (a Windows identity on a GPU no Windows bucket covers) the plan is INVALID at the GPU strings field (no 422:
    a saved device's strings fix it), never this host's strings; a saved device's strings do."""
    from lds.runtime.browser import gpu

    bare = {("gpu", "webgl.unmasked_renderer"): None, ("gpu", "webgl.unmasked_vendor"): None}
    auto = profile(webgl={"identity": "auto"})
    r = resolve(auto, {"s1": doc(ANDROID, bare)}, host())  # Android's own bucket, on any host and backend
    row = rows(r)["gpu.webgl.unmasked_renderer"]  # the launch's gpu.resolve applies the same bucket
    assert (row.plan, row.requested) == ("APPLY", gpu.table()["android"]["strings"][1]) and not errors(r)
    nvidia = host()
    nvidia.webgl_host = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (NVIDIA Corporation, NVIDIA GeForce "
                         "RTX 3070/PCIe/SSE2, OpenGL 4.5.0)", "webgl.extensions": ["A"]}  # fmt: skip
    on_gpu = profile(webgl={"identity": "auto", "backend": "gpu"})
    r = resolve(on_gpu, {"s1": doc(WIN, bare)}, nvidia)
    bad = errors(r)["gpu_strings_missing"]
    assert bad.parameter == "configuration_settings.webgl.identity" and "no windows bucket here" in bad.message
    assert rows(r)["gpu.webgl.unmasked_renderer"].plan == "UNSUPPORTED" and "host_platform" not in errors(r)
    assert "NVIDIA" not in str(r.env.webgl_identity if r.env else "")
    # WebGL auto under another OS's profile is SwiftShader (two modes): its Windows bucket, known before any probe
    soft = resolve(profile(webgl={"identity": "masked"}), {"s1": doc(WIN, bare)}, host())
    row = rows(soft)["gpu.webgl.unmasked_renderer"]
    assert (row.plan, row.requested) == ("APPLY", gpu.table()["windows"][0]["strings"][1]) and not errors(soft)
    on_gpu = profile(webgl={"identity": "masked", "backend": "gpu"})  # the host GPU, not probed yet: decided at start
    unchecked = resolve(on_gpu, {"s1": doc(WIN, bare)}, host())
    assert rows(unchecked)["gpu.webgl.unmasked_renderer"].plan == "INFO" and not errors(unchecked)
    saved = resolve(profile(webgl={"identity": "auto"}, sources={"gpu": "s2"}), {"s1": doc(ANDROID, bare),
                    "s2": doc(ANDROID)}, host())  # fmt: skip
    assert not errors(saved) and saved.env.webgl_identity.unmasked_renderer == "Mali-G710"
    assert not errors(resolve(auto, {"s1": doc(LINUX, bare)}, host()))  # this host's own platform: its bucket is fine


def test_the_host_gpu_renders_another_platforms_webgl_only_when_chosen():
    from lds.devicelab.resolve import DEVICE_GL

    # a device whose WebGL this host's GPU shows: another platform's draws on SwiftShader all the same (two modes)
    phone = doc(LINUX, {("platform", "os_family"): "android"})
    h = host(features=[*STOCK, "webgl_caps", "swiftshader_limits", "swiftshader_fp16", "angle_precision_highp"])
    seen = (*DEVICE_GL, "webgl.computed_precision")
    h.webgl_host = {**{k: phone.value("gpu", k) for k in seen}, "gpu.hardware": True}
    r = resolve(profile(), {"s1": phone}, h)
    assert rows(r)["gpu.backend"].requested == "swiftshader" and "GPU is no android device's" in rows(r)["gpu.backend"].reason
    assert r.env.webgl == "auto"  # the launch's auto decides it the same by the profile's OS (gpu.backend_for)
    assert "host_gpu_rendering" not in {i.code for i in r.issues}
    own = resolve(profile(), {"s1": doc(LINUX)}, h)  # this host's platform: its GPU, as before
    assert rows(own)["gpu.backend"].requested == "gpu" and "machine's" not in rows(own)["gpu.backend"].reason
    forced = resolve(profile(webgl={"backend": "gpu"}), {"s1": phone}, h)  # physical, like cross-arch: a warning
    warn = next(i for i in forced.issues if i.code == "host_gpu_rendering")
    assert warn.severity == "warning" and warn.parameter == "configuration_settings.webgl.backend"
    assert validate_profile(profile(webgl={"backend": "gpu"}), {"s1": phone}, h).status != "INVALID"


def test_validation_refuses_and_stored_os_reads_raw_documents():
    rep = validate_profile(profile(sources={"audio": "s2"}), {"s1": doc(WIN), "s2": doc(ANDROID)}, host())
    assert rep.status == "INVALID" and "foreign_platform" in {i.code for i in rep.issues}
    assert rep.validator_version == "5"  # a lab profile's: LabProfiles.revalidate_stale redoes older ones at start
    raw = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    assert stored_os(raw) == "macos" and stored_os({}) is None and stored_os(None) is None


def test_webkit_parameters():
    env = {"font_render": "system", "noise": "profile", "noise_seed": "0" * 32, "noise_surfaces": ["audio"]}
    out = webkit.engine_env(env, device={"raster": "apple"}, features={"font_render_system", "noise_surfaces"})
    assert out["LDS_FONT_RENDER"] == "system" and out["LDS_NOISE_SURFACES"] == "audio"
    assert "LDS_TEXT_RENDERING" not in out and out["LDS_SKIA_PORTABLE"] == "1"
    raster = webkit.engine_env({}, device={"raster": "apple", "host_raster": True})
    assert "LDS_SKIA_PORTABLE" not in raster and raster["LDS_TEXT_RENDERING"] == "apple"
    docs = {c: doc(MAC) for c in ("platform", "cpu", "browser", "capabilities", "audio", "display", "gpu", "fonts")}
    full = engines.session_device(docs, {})
    assert full.get("audio_dsp") == "apple" and full.get("nan") == "arm"
    native = engines.session_device(docs, {"host_classes": ["audio", "nan", "libm", "raster"], "audio_input": "none"})
    assert "audio_dsp" not in native and "nan" not in native and native["host_raster"] is True
    assert not [d for d in native.get("capture_devices") or [] if d[0] == "microphone"]
    assert "cpu.nan_sign" not in engines.engine_output_patches(docs, {"nan_canonical"}, ["nan"])


@pytest.mark.parametrize("cls", ["arm64", "x64-ml3"])
def test_explicit_classes_reach_the_consistency_report(cls):
    env = BrowserEnvironmentConfig(raster_arch=cls, host_classes=["audio"])
    from lds.services.consistency import Context, _param_status

    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.0.0", build_patch={"features": CLASS})
    st = _param_status(env, ctx)
    assert "audio_arch" not in st and st["raster_arch"] != "NATIVE"
    st = _param_status(env.model_copy(update={"host_classes": ["raster", "nan"]}), ctx)
    assert st["raster_arch"] == "NATIVE" and st["default_nan"] == "NATIVE" and "raster_vendor" not in st


def test_custom_phone_display_drives_available_area_outer_orientation_and_units():
    screen = {"width": 900, "height": 600}
    view = {"width": 900, "height": 500}
    config = profile(display={"source": "custom", "screen": screen, "viewport": view})
    r = resolve(config, {"s1": doc(ANDROID)}, host(features=[*STOCK, "screen_avail", "browser_controls"]))
    plan = rows(r)
    for name in ("display.avail", "display.outer"):
        assert plan[name].requested == {"x": 0, "y": 0, **screen}
    assert plan["display.orientation"].requested == "landscape-primary"
    assert plan["display.viewport_units"].requested == {"svh": 500, "lvh": 556, "dvh": 500}
    assert r.env.screen_avail.width == r.env.screen.width == 900


def test_custom_desktop_uses_its_taskbar_and_viewport():
    config = profile(display={"source": "custom", "screen": {"width": 900, "height": 600},
                              "viewport": {"width": 800, "height": 450}})
    r = resolve(config, {"s1": doc(WIN)}, host(features=[*STOCK, "screen_avail", "window"]))
    assert rows(r)["display.avail"].requested == {"x": 0, "y": 0, "width": 900, "height": 552}
    assert rows(r)["display.outer"].requested == emulation.desktop_window(r.env).model_dump()
    assert r.env.window.width <= 900 and r.env.window.height <= 600


def test_an_unrepresentable_work_area_is_not_used_to_frame_the_window():
    for width in (0, 20000):
        r = resolve(profile(), {"s1": doc(WIN, {("display", "avail_width"): width})}, host())
        assert rows(r)["display.avail"].plan == "UNSUPPORTED"
        assert r.env.screen_avail is None


def test_webkit_session_uses_the_profiles_viewport_and_resized_screen():
    from tests.unit.test_devicelab_engines import host as webkit_host

    source = doc(MAC)
    config = profile(display={"source": "custom", "screen": {"width": 1000, "height": 800},
                              "viewport": {"width": 900, "height": 650}})
    r = resolve(config, {"s1": source}, webkit_host())
    env = r.env.model_dump(mode="json", exclude_none=True)
    device = engines.session_device(engines.selected_docs({"s1": source}, r.sources), env)
    assert device["window"]["inner"] == rows(r)["display.viewport"].requested == {"width": 900, "height": 650}
    assert device["window"]["outer"] == rows(r)["display.outer"].requested
    assert 900 <= device["window"]["outer"]["width"] <= 1000
    assert device["avail"] == rows(r)["display.avail"].requested
    assert device["avail"]["width"] == 1000 and device["avail"]["height"] <= 800


def test_resized_webkit_available_area_keeps_bounds_for_rotated_ipados_and_offset_screens():
    ipad = doc(MAC, {
        ("platform", "os_family"): "ipados",
        ("display", "screen_width"): 768,
        ("display", "screen_height"): 1024,
        ("display", "avail_width"): 1024,
        ("display", "avail_height"): 768,
        ("display", "avail_left"): 0,
        ("display", "avail_top"): 0,
    })
    avail = engines.webkit_device({"platform": ipad}, {"screen": {"width": 1024, "height": 768}})["avail"]
    assert avail == {"left": 0, "top": 0, "width": 1024, "height": 768}
    secondary = doc(MAC, {
        ("display", "screen_width"): 1440,
        ("display", "screen_height"): 900,
        ("display", "avail_width"): 1440,
        ("display", "avail_height"): 875,
        ("display", "avail_left"): 1728,
        ("display", "avail_top"): 25,
    })
    avail = engines.webkit_device({"platform": secondary}, {"screen": {"width": 1000, "height": 800}})["avail"]
    assert avail == {"left": 0, "top": 25, "width": 1000, "height": 775}
