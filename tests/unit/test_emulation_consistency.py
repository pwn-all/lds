import base64
import json
import sys

import pytest

from lds.runtime.browser import emulation, gpu
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.template import DeviceTemplateDoc
from lds.services.consistency import FAIL_CLOSED, Context, validate

pytestmark = pytest.mark.usefixtures("x86_host", "linux_gpu_host")  # a Linux PC's class rows (AVX2, FMA), whatever runs this


def env(**kw):
    return BrowserEnvironmentConfig.model_validate(kw)


def keyboard_flag(e):
    """--lds-keyboard-layout of the layout of the profile's language (emulation.keyboard_layout)."""
    layout = json.dumps(emulation.keyboard_layout(e), ensure_ascii=False)
    return f"--lds-keyboard-layout={base64.b64encode(layout.encode()).decode()}"


def test_devtools_sends_nothing():
    # every value is a launch switch: no DevTools override, whatever the build; CPU throttling
    # too since patch 0070: the module has no DevTools command left
    assert not hasattr(emulation, "page_commands")


def test_device_metrics_touch_media_geolocation_are_switches():
    e = env(
        viewport={"width": 400, "height": 800},
        screen={"width": 400, "height": 860},
        mobile=True,
        max_touch_points=10,
        color_scheme="dark",
        reduced_motion="reduce",
        forced_colors="active",
        geolocation={"latitude": -23.55, "longitude": -46.63, "accuracy": 30},
        keep_active=True,
    )
    native = set(emulation.native_flags(e, emulation.NATIVE_FEATURES))
    assert {
        "--lds-screen=400x860",
        "--lds-viewport=400x800",
        "--lds-mobile",
        "--lds-color-scheme=dark",
        "--lds-forced-colors=active",
        "--lds-geolocation=-23.55,-46.63,30.0",
        "--lds-keep-focused",
        "--lds-keep-visible",
    } <= native
    lds = ("--lds-screen", "--lds-viewport", "--lds-mobile", "--lds-color", "--lds-forced", "--lds-geo")
    assert not any(f.startswith(lds) for f in emulation.native_flags(e, frozenset()))
    flags = emulation.chromium_flags(e)  # Chromium's own switches: touch (mobile implies it) and reduced motion
    assert "--touch-events=enabled" in flags and "--force-prefers-reduced-motion" in flags
    # an Android phone's editing behaviour rides along (one --blink-settings, Chromium reads the last)
    edit = "editingBehaviorType=3,selectTrailingWhitespaceEnabled=false,forceAndroidOverlayScrollbar=true"
    assert f"--blink-settings=maxTouchPoints=10,{emulation.TOUCH_SETTINGS},{edit}" in flags
    assert "--window-size=400,800" in flags
    plain = emulation.chromium_flags(env(touch=False, reduced_motion="no-preference"))
    assert "--force-prefers-no-reduced-motion" in plain
    assert not any(f.startswith(("--touch-events", "--blink-settings")) for f in plain)  # no touch: the host's
    # Chromium has no no-preference color scheme: light, like a device without a preference
    assert "--lds-color-scheme=light" in emulation.native_flags(env(color_scheme="no-preference"), {"color_scheme"})
    # every profile has its device class's CPU raster and WebAudio code paths: x86-64 for an identity that names no
    # ARM device
    surfaces = emulation.device_surface_flags(env(), emulation.NATIVE_FEATURES)
    assert emulation.native_flags(env(), emulation.NATIVE_FEATURES) == [
        *surfaces,
        "--lds-locale=en-US",
        keyboard_flag(env()),  # the language's layout, not this host's X keyboard
        "--lds-widevine",  # the CDM's component, as in Chrome; protected content stays blocked (profile_prefs)
        "--lds-raster-arch=x64-ml3",
        "--disable-accelerated-2d-canvas",  # the class's CPU raster, not this host's GPU
        "--lds-raster-vendor=intel",  # never this host's own estimates
        "--lds-audio-arch=x64-avx",
    ]


def test_the_2d_canvas_is_drawn_where_webgl_is_on_the_hosts_gpu_and_never_on_swiftshader():
    """On this host's GPU (WebGL gpu, or auto the launch settled as gpu) Chrome's own rule stays: a page's canvas is
    drawn on the GPU, one it reads often on the CPU in the device class's raster (--lds-raster-arch). Off it the 2D
    canvas is the class's CPU raster (stock --disable-accelerated-2d-canvas; WebGL stays on SwiftShader): SwiftShader's
    GPU raster draws a fingerprinting script's 2x2 arc as no Chrome does (255255255255128128128255191191191255000255,
    no Chrome's; the CPU raster of every class 255255255255192192192255244244244255535353255, Chrome's); a class left to
    this host, no switch; portable_rendering sends it once."""
    off = "--disable-accelerated-2d-canvas"

    def all_flags(e):
        return [*emulation.chromium_flags(e), *emulation.native_flags(e, emulation.NATIVE_FEATURES)]

    for webgl in ("auto", "disabled", "swiftshader"):
        assert all_flags(env(webgl=webgl)).count(off) == 1
    on_gpu = all_flags(env(webgl="gpu"))
    assert off not in on_gpu and "--lds-raster-arch=x64-ml3" in on_gpu
    assert off not in all_flags(gpu.resolve(env(), {"gpu.hardware": True}))  # auto on a host with a GPU
    assert off in all_flags(gpu.resolve(env(), {"gpu.hardware": False}))
    win = env(user_agent=WIN_UA, platform="Win32")  # another OS's profile: SwiftShader, so the CPU raster
    assert off in all_flags(gpu.resolve(win, {"gpu.hardware": True}))
    assert off not in all_flags(gpu.resolve(win.model_copy(update={"webgl": "gpu"}), {"gpu.hardware": True}))
    assert off not in all_flags(env(webgl="gpu", host_classes=["raster"]))
    assert all_flags(env(webgl="gpu", portable_rendering=True)).count(off) == 1
    assert off not in emulation.native_flags(env(webgl="gpu"), frozenset())  # no raster_arch feature: no class


def test_an_unavailable_class_still_draws_the_2d_canvas_on_the_cpu(monkeypatch):
    """A Windows identity on an Apple Silicon Mac (no x64 class there) on SwiftShader: no
    --lds-raster-arch, but the 2D canvas on this host's CPU raster (as Chrome draws it), not SwiftShader's GPU
    raster; the validator says whose code paths draw it."""
    monkeypatch.setattr(emulation.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(emulation, "host_cpu_flags", frozenset)
    win = env(webgl="swiftshader", user_agent=WIN_UA)
    flags = emulation.native_flags(win, emulation.NATIVE_FEATURES)
    assert "--disable-accelerated-2d-canvas" in flags and not any(f.startswith("--lds-raster-arch") for f in flags)
    feats = {"features": sorted(emulation.NATIVE_FEATURES)}
    r = validate(win, ctx(build_patch=feats))
    why = next(i["message"] for i in r.issues if i["code"] == "raster_arch_unavailable")
    assert "2D canvas drawn on the CPU is drawn in this host's code paths" in why, why

    def fp16(**kw):  # an Android identity at binary16 on SwiftShader: the row names the 2D canvas's real path
        phone = env(user_agent=ANDROID_UA, webgl="swiftshader", **kw)
        r = validate(phone, ctx(build_patch=feats, gpu_baseline={"gpu.hardware": False}))
        return next(i["message"] for i in r.issues if i["code"] == "shader_precision_fp16")

    assert "in the device class's raster" in fp16()  # arm64's class is this arm64 host's own
    assert "drawn on SwiftShader too" in fp16(host_classes=["raster"])
    assert "portable_rendering" in fp16(portable_rendering=True)
    monkeypatch.setattr(emulation.platform, "machine", lambda: "x86_64")  # x86 without AVX2 and FMA
    assert "on the CPU in this host's raster (the class is unavailable" in fp16()


def test_new_profiles_noise_getimagedata_as_their_exports():
    """A canvas-tampering check exports a canvas, decodes it into another and compares getImageData of
    both; the readback noise (patch 0059, idempotent) is on for every new profile, so the two agree."""
    from lds.services.profiles import NEW_PROFILE_ENV

    assert NEW_PROFILE_ENV["noise"] == "profile" and NEW_PROFILE_ENV["noise_readback"] is True
    flags = emulation.native_flags(env(noise="profile", noise_seed="0" * 32, noise_readback=True),
                                   emulation.NATIVE_FEATURES)  # fmt: skip
    assert "--lds-farbling-readback" in flags


def test_the_editors_new_profile_draft_has_the_servers_protections():
    """The editor shows a new profile's protections in its draft (frontend draft.ts NEW_PROFILE_ENV); a key missing
    there is sent as the schema default and the server's never applies (noise_readback stayed off)."""
    import re
    from pathlib import Path

    from lds.services.profiles import NEW_PROFILE_ENV

    ts = (Path(__file__).resolve().parents[2] / "frontend/src/views/profiles/editor/draft.ts").read_text()
    block = ts.split("const NEW_PROFILE_ENV: Partial<Environment> = {", 1)[1].split("\n}\n", 1)[0]
    assert set(re.findall(r"^  (\w+):", block, re.M)) == set(NEW_PROFILE_ENV)
    assert "noise_readback: true," in block


def test_native_labels_for_device_metrics_and_media():
    e = env(
        screen={"width": 400, "height": 860},
        viewport={"width": 400, "height": 800},
        mobile=True,
        color_scheme="no-preference",
        forced_colors="none",
        reduced_motion="reduce",
        touch=True,
    )
    full = validate(e, ctx(build_patch={"features": sorted(emulation.NATIVE_FEATURES)}))
    p = full.params
    assert p["screen"] == p["viewport"] == p["color_scheme"] == p["forced_colors"] == "NATIVE (LDS patch)"
    assert p["touch"] == p["reduced_motion"] == p["device_scale_factor"] == "NATIVE"
    assert [k for k, v in p.items() if v == "EMULATED"] == []  # nothing over DevTools, throttling neither (0070)
    assert p["cpu_throttling_rate"] == "NATIVE (LDS patch)"
    assert codes(full)["color_scheme_light"] == "info"
    older = validate(e, ctx(build_patch={"features": ["keep_visible"]}))
    assert older.params["screen"] == older.params["viewport"] == older.params["color_scheme"] == "UNSUPPORTED"
    assert {
        "screen_unsupported",
        "viewport_unsupported",
        "color_scheme_unsupported",
        "forced_colors_unsupported",
        "mobile_unsupported",
    } <= set(codes(older))
    assert "color_scheme_light" not in codes(older)


def test_geolocation_without_the_patch_fails_closed():
    e = env(geolocation={"latitude": 1.5, "longitude": 2.5})
    r = validate(e, ctx(build_patch={"features": ["platform"]}))
    assert r.params["geolocation"] == "UNSUPPORTED" and codes(r)["geolocation_unsupported"] == "error"
    assert "geolocation_unsupported" in FAIL_CLOSED
    ok = validate(e, ctx(build_patch={"features": ["geolocation"]}))
    assert ok.params["geolocation"] == "NATIVE (LDS patch)" and "geolocation_unsupported" not in codes(ok)


def test_flags_and_process_env():
    e = env(
        timezone="Europe/Paris", languages=["fr-FR", "fr"], webgl="swiftshader", webrtc_policy="disable_non_proxied_udp"
    )
    flags = emulation.chromium_flags(e)
    assert "--lang=fr-FR" in flags and "--accept-lang=fr-FR,fr" in flags
    assert "--use-angle=swiftshader" in flags
    assert not any("webrtc" in f for f in flags)
    assert emulation.profile_prefs(e, "allow") == {
        "profile": {"cookie_controls_mode": 2},
        "webrtc": {"ip_handling_policy": "disable_non_proxied_udp"},
        "plugins": {"always_open_pdf_externally": None},
        "spellcheck": {"dictionary": None},  # background networking on: Chromium's own default language comes back
        "webkit": {"webprefs": {"fonts": None, "encrypted_media_enabled": False, "minimum_logical_font_size": None}},
        "cpu_performance_tier_override": None,  # no thread count of its own: the host's class
        "intl": {"selected_languages": "fr-FR,fr", "accept_languages": "fr-FR,fr"},  # patch 0094 moves them
    }
    assert emulation.process_env(e) == {"TZ": "Europe/Paris", "LANGUAGE": "fr_FR:fr"}  # Linux's UI language


def ctx(**kw):
    base = dict(runtime="chromium", isolation="process", build_version="141.0.7390.37", host="linux")
    base.update(kw)
    return Context(**base)


def codes(report):
    return {i["code"]: i["level"] for i in report.issues}


def test_brave_and_samsung_internet_send_no_trust_anchor_ids():
    """Their ClientHello has 16 extensions, Chrome's 17 (0xca34): a stock feature switch, no rebuild."""
    for brand in ("Brave", "Samsung Internet"):
        flags = emulation.chromium_flags(env(client_hints={"platform": "Android", "brand": brand}))
        assert "TLSTrustAnchorIDs" in next(f for f in flags if f.startswith("--disable-features=")), brand
    chrome = emulation.chromium_flags(env(client_hints={"platform": "Android", "brand": "Google Chrome"}))
    assert not any("TLSTrustAnchorIDs" in f for f in chrome)
    # s7: Device Lab copies Samsung Internet's brand list verbatim (30 says "Samsung Browser") and leaves brand unset;
    # its UA token alone is enough too; Brave's UA is Chrome's, so Device Lab sets tls_trust_anchor_ids from its hello
    samsung = [{"brand": "Samsung Browser", "version": "30"}, {"brand": "Chromium", "version": "143"}]
    for e in (env(client_hints={"platform": "Android", "brands": samsung, "full_version_list": samsung}),
              env(user_agent="Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko) "
                             "SamsungBrowser/30.0 Chrome/143.0.0.0 Mobile Safari/537.36"),
              env(tls_trust_anchor_ids=False)):  # fmt: skip
        assert not emulation.trust_anchor_ids(e) and any("TLSTrustAnchorIDs" in f for f in emulation.chromium_flags(e))
    assert emulation.trust_anchor_ids(env(tls_trust_anchor_ids=True, client_hints={"platform": "Android",
                                                                                    "brand": "Brave"}))  # fmt: skip


def test_a_tls13_minimum_warns_of_a_cipher_list_no_browser_sends():
    assert codes(validate(BrowserEnvironmentConfig(tls_min_version="tls1.3"), ctx()))["tls_min_version_ciphers"] == (
        "warning")  # fmt: skip
    assert "tls_min_version_ciphers" not in codes(validate(BrowserEnvironmentConfig(tls_min_version="tls1.2"), ctx()))


def test_validator_flags_inconsistencies():
    r = validate(
        env(
            user_agent="Mozilla/5.0 Chrome/120.0.0.0",
            viewport={"width": 2000, "height": 900},
            screen={"width": 1920, "height": 1080},
            device_memory=8,
        ),
        ctx(),
    )
    c = codes(r)
    assert c["ua_version_mismatch"] == "warning"
    assert c["viewport_exceeds_screen"] == "error"
    assert c["device_memory_unsupported"] == "warning"
    assert r.state == "invalid"
    assert r.params["device_memory"] == "UNSUPPORTED"
    assert r.params["timezone"] == "NATIVE"


def test_validator_tunnels_need_os_isolation_and_vm_is_rejected():
    assert codes(validate(env(), ctx(network_kind="wireguard")))["tunnel_needs_os_isolation"] == "error"
    assert codes(validate(env(), ctx(isolation="vm")))["vm_unsupported"] == "error"
    assert codes(validate(env(), ctx(build_version=None)))["no_browser"] == "error"


def test_validator_patched_build_and_compat_preset():
    tpl = DeviceTemplateDoc(
        id="ios",
        name="iOS",
        kind="ios_preset",
        backend="chromium_mobile_emulation",
        os="ios",
        compatibility_preset=True,
    )
    r = validate(env(device_memory=4), ctx(template=tpl, build_patch={"features": ["device_memory"]}))
    c = codes(r)
    assert "compat_preset" in c and "os_emulated" in c
    assert "device_memory_unsupported" not in c
    assert r.params["device_memory"] == "EMULATED (LDS patch)"  # a reported value: the memory is this machine's


def test_native_mode_moves_parameters_from_cdp_to_switches():
    import base64
    import json

    e = env(
        user_agent="UA",
        platform="Win32",
        timezone="Asia/Tokyo",
        hardware_concurrency=4,
        device_memory=8,
        color_depth=30,
        client_hints={
            "brands": [{"brand": "Chromium", "version": "157"}],
            "full_version_list": [{"brand": "Chromium", "version": "157.0.8103.78"}],
            "platform": "Windows",
            "mobile": False,
        },
    )
    native = emulation.NATIVE_FEATURES
    flags = emulation.native_flags(e, native)
    meta = json.loads(base64.b64decode(next(f for f in flags if f.startswith("--lds-ua-metadata=")).split("=", 1)[1]))
    assert meta["platform"] == "Windows" and meta["fullVersion"] == "157.0.8103.78"
    assert {
        "--lds-platform=Win32",
        "--lds-hardware-concurrency=4",
        "--lds-device-memory=8",
        "--lds-color-depth=30",
        "--lds-timezone=Asia/Tokyo",
        "--lds-locale=en-US",
    } <= set(flags)
    assert "--lds-vendor=Apple Computer, Inc." in emulation.native_flags(env(vendor="Apple Computer, Inc."), native)
    assert emulation.native_flags(e, frozenset()) == []
    # a verified build without navigator.platform gets no DevTools fallback: the value is UNSUPPORTED and the
    # validator says the real one is reported
    older = native - {"platform"}
    assert not any(f.startswith("--lds-platform=") for f in emulation.native_flags(e, older))
    r = validate(e, ctx(build_patch={"features": sorted(older)}))
    assert r.params["platform"] == "UNSUPPORTED" and {"platform_unsupported"} <= {i["code"] for i in r.issues}
    full = validate(e, ctx(build_patch={"features": sorted(native)}))
    assert not {i["code"] for i in full.issues} & {"platform_unsupported", "client_hints_unsupported"}
    assert full.params["client_hints"] == full.params["timezone"] == "NATIVE (LDS patch)"
    assert full.params["platform"] == "EMULATED (LDS patch)"  # a reported value: the OS is this machine's


def test_webrtc_in_proxy_mode_depends_on_the_udp_relay_patch():
    def msg(features):
        r = validate(
            env(webrtc_policy="default"),
            ctx(network_kind="socks5", network_udp=True, build_patch={"features": features}),
        )
        return next(i["message"] for i in r.issues if i["code"] == "webrtc_forced")

    assert "LDS patch" in msg(["udp_relay"]) and "default_public_interface_only" in msg(["udp_relay"])
    assert "disable_non_proxied_udp" in msg([]) and "LDS-patched Chromium build relays" in msg([])
    # disable_non_proxied_udp with a relaying proxy: the relay runs, but WebRTC sends no UDP, and the validator says so
    no_udp = env(webrtc_policy="disable_non_proxied_udp")
    r = validate(no_udp, ctx(network_kind="socks5", network_udp=True, build_patch={"features": ["udp_relay"]}))
    assert "webrtc_no_udp" in {i["code"] for i in r.issues}
    # auto (the default, R3) resolves to the relay's policy, and the row says it is resolved, not set
    r = validate(env(), ctx(network_kind="socks5", network_udp=True, build_patch={"features": ["udp_relay"]}))
    forced = next(i["message"] for i in r.issues if i["code"] == "webrtc_forced")
    assert env().webrtc_policy == "auto" and "auto resolves to default_public_interface_only" in forced


def test_background_networking_switches_and_sensor_block(linux_host):
    off = emulation.chromium_flags(env())
    assert not {"--disable-background-networking", "--disable-component-update"} & set(off)
    assert not [f for f in off if f.startswith("--disable-features=")]
    on = emulation.chromium_flags(env(disable_background_networking=True, webgpu="disabled"))
    assert {"--disable-background-networking", "--disable-component-update"} <= set(on)
    # what those switches leave on, in the one --disable-features Chromium reads (with the profile's own)
    (features,) = [f.partition("=")[2].split(",") for f in on if f.startswith("--disable-features=")]
    assert features == ["WebGPUService", *emulation.QUIET_START] and len(emulation.QUIET_START) == 4
    quiet = emulation.profile_prefs(env(disable_background_networking=True), "allow")
    assert quiet["spellcheck"] == {"dictionary": ""}  # no default dictionary; the user's own list is never written
    perms = {"camera": "granted", "gyroscope": "granted"}
    assert emulation.permission_overrides(env(), perms) == perms
    blocked = emulation.permission_overrides(env(block_sensors=True), perms)
    assert blocked == {"camera": "granted", "accelerometer": "denied", "gyroscope": "denied", "magnetometer": "denied"}
    r = validate(env(block_sensors=True, disable_background_networking=True), ctx(permissions=perms))
    assert r.params["block_sensors"] == r.params["disable_background_networking"] == "NATIVE"
    warn = next(i for i in r.issues if i["code"] == "sensors_blocked")
    assert warn["level"] == "warning" and "gyroscope=granted" in warn["message"]
    assert "sensors_blocked" not in codes(validate(env(block_sensors=True), ctx(permissions={"gyroscope": "denied"})))


def test_permissions_are_content_settings_not_devtools(tmp_path):
    """Every permission is a `*,*` content-setting exception in Default/Preferences, written before launch; one the
    profile no longer sets is removed, and the browser's own settings stay. Nothing goes through Browser.setPermission."""
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    perms = emulation.permission_overrides(env(block_sensors=True), {"camera": "granted", "gyroscope": "granted"})
    exc = emulation.permission_prefs({**perms, "notifications": "prompt", "background-sync": "prompt"})
    exc = exc["profile"]["content_settings"]["exceptions"]
    assert exc["media_stream_camera"] == {"*,*": {"setting": 1}}  # ALLOW: Chromium refuses it as a camera default
    assert exc["sensors"] == {"*,*": {"setting": 2}} and exc["notifications"] == {"*,*": {"setting": 3}}
    assert exc["background_sync"] == exc["geolocation"] == {"*,*": None}  # no prompt state / not set: removed
    assert emulation.unapplied_permissions(
        {"background-sync": "prompt", "clipboard-write": "denied", "screen-wake-lock": "granted", "midi": "prompt"}
    ) == ["background-sync=prompt", "clipboard-write=denied"]
    warn = next(i for i in validate(env(), ctx(permissions={"clipboard-write": "denied"})).issues
                if i["code"] == "permission_unsupported")
    assert warn["level"] == "warning" and "clipboard-write=denied" in warn["message"]

    def launch_prefs(permissions, existing):
        ud = tmp_path / "ud"
        (ud / "Default").mkdir(parents=True, exist_ok=True)
        (ud / "Default" / "Preferences").write_text(json.dumps(existing))
        spec = RuntimeSpec(profile_id="p", chrome_path="/x", args=[], env={}, user_data_dir=str(ud), lock_path="l",
                           log_dir=str(tmp_path), socket_path="s", status_path="st", environment={},
                           permissions=permissions, prefs={"profile": {"cookie_controls_mode": 1}})
        RuntimeHost(spec, install_signal_handlers=False)._apply_prefs()
        return json.loads((ud / "Default" / "Preferences").read_text())

    site = {"https://a.example:443,*": {"setting": 2}}
    data = launch_prefs({"geolocation": "granted"}, {"profile": {"content_settings": {"exceptions": {
        "geolocation": site, "notifications": {"*,*": {"setting": 1}}}}, "default_content_setting_values": {"popups": 1}}})
    exc = data["profile"]["content_settings"]["exceptions"]
    assert exc["geolocation"] == {**site, "*,*": {"setting": 1}}  # the browser's per-site choice stays
    assert exc["notifications"] == {}  # set by LDS earlier, no longer in the profile
    assert data["profile"]["default_content_setting_values"] == {"popups": 1} and data["profile"]["cookie_controls_mode"] == 1
    assert launch_prefs({}, data)["profile"]["content_settings"]["exceptions"]["geolocation"] == site


def test_vendor_without_patch_0008_is_reported_unsupported():
    assert codes(validate(env(vendor="Apple Computer, Inc."), ctx()))["vendor_unsupported"] == "warning"
    patched = validate(env(vendor="Apple Computer, Inc."), ctx(build_patch={"features": ["vendor"]}))
    assert "vendor_unsupported" not in codes(patched) and patched.params["vendor"] == "EMULATED (LDS patch)"


def test_report_names_the_network_check_timezone_and_coordinates_came_from():
    net = {"network": "exit-de", "checked_at": "2026-11-18 10:00 UTC", "timezone": "Europe/Berlin",
           "latitude": 52.52, "longitude": 13.405, "geo_source": "GeoLite2-City"}  # fmt: skip
    same = validate(env(timezone="Europe/Berlin", geolocation={"latitude": 52.52, "longitude": 13.405},
                        follow_exit=False), ctx(network_check=net))  # fmt: skip
    msgs = {i["code"]: i["message"] for i in same.issues}
    assert "'exit-de' at 2026-11-18 10:00 UTC, GeoLite2-City" in msgs["timezone_matches_network"]
    assert "exit-de" in msgs["geolocation_matches_network"] and "timezone_vs_network" not in msgs
    other = codes(validate(env(timezone="UTC", geolocation={"latitude": 1, "longitude": 2}, follow_exit=False),
                           ctx(network_check=net)))  # fmt: skip
    assert other["timezone_vs_network"] == "warning" and "geolocation_matches_network" not in other
    assert codes(validate(env(), ctx(network_check=net)))["timezone_from_network"] == "info"
    assert not {"timezone_vs_network", "timezone_matches_network"} & set(codes(validate(env(timezone="UTC"), ctx())))
    # follow_exit (the default): the exit's zone over the field, and its country's languages
    follows = {i["code"]: i for i in validate(env(timezone="UTC"), ctx(network_check={**net, "country_code": "DE"})).issues}
    assert "timezone_vs_network" not in follows and follows["timezone_from_network"]["level"] == "info"
    assert "de, de-DE, en-US, en" in follows["place_from_network"]["message"]
    assert "place_network_unknown" in codes(validate(env(), ctx(network_check=net)))


def test_font_presets_are_valid_font_sets():
    from lds.schemas.environment import FontSet
    from lds.services.font_presets import PRESETS

    assert [p["id"] for p in PRESETS] == ["windows-11", "macos", "linux"]  # Android's: its fonts.xml
    for p in PRESETS:
        fs = FontSet.model_validate({"families": p["families"], "aliases": p["aliases"]})
        assert len(set(fs.families)) == len(fs.families)
        assert set(fs.aliases) <= set(fs.families) and set(fs.aliases.values()) <= set(fs.families)


PRIVACY = dict(
    webgpu="disabled",
    global_privacy_control=True,
    netinfo="4g",
    battery="fixed",
    webrtc_policy="off",
    strip_tracking_params=True,
    do_not_track=True,
)


def test_privacy_options_keep_the_browser_default_until_set(linux_host):
    assert BrowserEnvironmentConfig().model_dump(include={"webgpu", "battery", "netinfo", "do_not_track"}) == {
        "webgpu": "gpu",
        "battery": "host",
        "netinfo": "host",
        "do_not_track": None,  # the profile's own Chromium setting is left alone
    }
    plain = env()
    assert not any("features" in f or "effective-connection" in f for f in emulation.chromium_flags(plain))
    # a Linux desktop's class: no sensors, on mains, no voices, no platform authenticator
    no_voices = ["--lds-speech-voices=W10="] if sys.platform in ("win32", "darwin") else []  # not the host's voices
    assert emulation.native_flags(plain, emulation.NATIVE_FEATURES) == [
        "--lds-sensors=none", "--lds-battery=1,1,0,0", *no_voices, "--lds-speech-recognition=no-speech",
        "--lds-webauthn=eyJ1dnBhYSI6IGZhbHNlLCAiY29uZGl0aW9uYWwiOiB0cnVlLCAiaHlicmlkIjogZmFsc2V9",
        "--lds-locale=en-US", keyboard_flag(plain), "--lds-widevine", "--lds-raster-arch=x64-ml3",
        "--disable-accelerated-2d-canvas",
        "--lds-raster-vendor=intel", "--lds-audio-arch=x64-avx",
    ]  # fmt: skip
    assert emulation.profile_prefs(plain, "allow") == {
        "profile": {"cookie_controls_mode": 2},
        "webrtc": {"ip_handling_policy": "disable_non_proxied_udp"},  # every profile
        "plugins": {"always_open_pdf_externally": None},
        "spellcheck": {"dictionary": None},
        "webkit": {
            "webprefs": {"fonts": None, "encrypted_media_enabled": False, "minimum_logical_font_size": None}
        },  # Linux's generic families
        "cpu_performance_tier_override": None,
        "intl": {"selected_languages": "en-US,en", "accept_languages": "en-US,en"},
    }


def test_privacy_options_flags_and_prefs(linux_host):
    e = env(**PRIVACY)
    assert {
        "--disable-features=WebGPUService",
        "--enable-features=GlobalPrivacyControlForce",
        "--force-effective-connection-type=4G",
    } <= set(emulation.chromium_flags(e))
    lds = {"--lds-battery-fixed", "--lds-webrtc-off", "--lds-strip-tracking-params"}
    assert lds <= set(emulation.native_flags(e, emulation.NATIVE_FEATURES))
    assert not lds & set(emulation.native_flags(e, frozenset()))
    # "off" without patch 0009 still gets the strictest IP handling policy; DNT is written once it is managed
    assert emulation.profile_prefs(e, "allow") == {
        "profile": {"cookie_controls_mode": 2},
        "webrtc": {"ip_handling_policy": "disable_non_proxied_udp"},
        "enable_do_not_track": True,
        "plugins": {"always_open_pdf_externally": None},
        "spellcheck": {"dictionary": None},
        "webkit": {
            "webprefs": {"fonts": None, "encrypted_media_enabled": False, "minimum_logical_font_size": None}
        },  # Linux's generic families
        "cpu_performance_tier_override": None,
        "intl": {"selected_languages": "en-US,en", "accept_languages": "en-US,en"},
    }
    assert emulation.profile_prefs(env(do_not_track=False), "allow")["enable_do_not_track"] is False


ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile Safari/537.36"
)
WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"


def test_android_class_profiles_have_no_pdf_viewer():
    """Chrome on Android has no PDF plugins and pdfViewerEnabled false: the stock pref, Android-class only."""
    for android in (env(user_agent=ANDROID_UA, mobile=True), env(platform="Linux armv81", mobile=True)):
        assert emulation.profile_prefs(android, "allow")["plugins"] == {"always_open_pdf_externally": True}
        assert codes(validate(android, ctx()))["android_no_pdf_viewer"] == "info"
    desktop = env(user_agent=ANDROID_UA.replace("Linux; Android 10; K", "X11; Linux x86_64").replace(" Mobile", ""))
    for other in (desktop, env()):  # None: an earlier Android run's pref is removed from Default/Preferences
        assert emulation.profile_prefs(other, "allow")["plugins"] == {"always_open_pdf_externally": None}
    assert "android_no_pdf_viewer" not in codes(validate(desktop, ctx()))


def test_portable_rendering_is_opt_in_with_stock_switches():
    """P1: Skia's baseline code paths and a software 2D canvas, labelled NATIVE with the speed cost."""
    flags = {"--disable-skia-runtime-opts", "--disable-accelerated-2d-canvas"}
    assert not flags & set(emulation.chromium_flags(env()))
    on = env(portable_rendering=True)
    assert flags <= set(emulation.chromium_flags(on))
    r = validate(on, ctx())
    assert r.params["portable_rendering"] == "NATIVE" and codes(r)["portable_rendering"] == "info"
    assert "slower" in next(i["message"] for i in r.issues if i["code"] == "portable_rendering")


def test_display_and_automation_are_reported_as_they_are():
    """Headed on the host's display, on an LDS-managed Xvfb, or headless with a warning; R1: an automation
    channel says pages see navigator.webdriver true."""
    assert not {"virtual_display", "headless_fallback", "headless", "no_display"} & set(codes(validate(env(), ctx())))
    assert codes(validate(env(), ctx(display_available=False, xvfb_available=True)))["virtual_display"] == "info"
    xvfb_headed = codes(validate(env(headless=False), ctx(display_available=False, xvfb_available=True)))
    assert "no_display" not in xvfb_headed and xvfb_headed["virtual_display"] == "info"
    phone, xvfb = env(screen={"width": 412, "height": 924}), {"display_available": False, "xvfb_available": True}

    def note(c):
        return next(i["message"] for i in validate(phone, c).issues if i["code"] == "virtual_display")

    # room for Chrome's window only where pages see --lds-screen, as display.screen_size sizes it
    assert "room for Chrome's whole window" in note(ctx(**xvfb, build_patch={"features": ["screen"]}))
    assert "room" not in note(ctx(**xvfb))
    assert codes(validate(env(), ctx(display_available=False)))["headless_fallback"] == "warning"
    assert codes(validate(env(headless=False), ctx(display_available=False)))["no_display"] == "error"
    assert codes(validate(env(headless=True), ctx(xvfb_available=True)))["headless"] == "info"
    assert "automation_webdriver" not in codes(validate(env(), ctx()))
    assert codes(validate(env(), ctx(automation=True)))["automation_webdriver"] == "info"
    # automation stealth (patch 0063): said, and refused on a build without it
    on = {"automation": True, "automation_stealth": True}
    stealth = validate(env(), ctx(**on, build_patch={"features": ["automation_stealth"]}))
    assert codes(stealth)["automation_webdriver"] == "info" and "automation_stealth_unsupported" not in codes(stealth)
    said = next(i["message"] for i in stealth.issues if i["code"] == "automation_webdriver")
    assert "navigator.webdriver = false" in said
    assert codes(validate(env(), ctx(**on)))["automation_stealth_unsupported"] == "error"


def test_privacy_options_labels():
    e = env(**PRIVACY)
    patched = ctx(
        build_version="157.0.8103.78",
        build_patch={"features": ["battery_fixed", "webrtc_off", "strip_tracking_params"]},
    )
    r = validate(e, patched)
    assert {r.params[k] for k in ("webrtc_policy", "battery", "strip_tracking_params")} == {"NATIVE (LDS patch)"}
    assert {r.params[k] for k in ("webgpu", "netinfo", "global_privacy_control", "do_not_track")} == {"NATIVE"}
    c = codes(r)
    assert c["webgpu_disabled"] == c["netinfo_4g"] == "info"
    assert c["webrtc_off"] == "warning"  # selectable, but video calls break and no Chrome lacks the API
    assert "video calls" in next(i["message"] for i in r.issues if i["code"] == "webrtc_off")
    assert not {"battery_unsupported", "strip_tracking_params_unsupported", "gpc_unsupported"} & set(c)
    stock = validate(e, ctx(build_version="141.0.7390.37"))
    c = codes(stock)
    # a protection the user turned on that the build cannot apply: the start is refused (FAIL_CLOSED), as noise
    assert c["webrtc_off_unsupported"] == c["battery_unsupported"] == c["strip_tracking_params_unsupported"] == "error"
    assert {"webrtc_off_unsupported", "battery_unsupported", "strip_tracking_params_unsupported"} <= FAIL_CLOSED
    assert c["gpc_unsupported"] == "warning" and stock.state == "invalid"
    assert {stock.params[k] for k in ("webrtc_policy", "battery", "global_privacy_control")} == {"UNSUPPORTED"}
    # not turned on: nothing patched, nothing unsupported
    off = validate(env(), patched)
    assert {off.params[k] for k in ("webrtc_policy", "battery", "strip_tracking_params")} == {"NATIVE"}
    assert {validate(env(), ctx(build_version="141.0.7390.37")).params[k] for k in ("battery", "strip_tracking_params")} == {"NATIVE"}
    current = validate(e, ctx(build_version="159.0.8154.112"))
    assert current.params["global_privacy_control"] == "NATIVE" and "gpc_unsupported" not in codes(current)
    newer = validate(e, ctx(build_version="160.0.0.0"))
    assert newer.params["global_privacy_control"] == "UNSUPPORTED" and codes(newer)["gpc_unsupported"] == "warning"
    # WebRTC off is never "forced" to another policy in proxy mode
    proxied = validate(e, ctx(network_kind="socks5", network_udp=True, build_patch={"features": ["udp_relay"]}))
    assert "webrtc_forced" not in codes(proxied)


def test_masked_identity_without_a_bucket_says_what_webgpu_reports(linux_gpu_host):
    def masked(features):
        r = validate(env(webgl_identity={"mode": "masked"}), ctx(build_patch={"features": features}))
        return next(i["message"] for i in r.issues if i["code"] == "webgl_identity_no_bucket")

    # not checked yet: WEBGL_debug_renderer_info removed; patch 0011 empties GPUAdapterInfo too, as Firefox
    assert "GPUAdapterInfo strings are empty" in masked(["webgl_identity", "webgpu_adapter_masked"])
    assert "GPUAdapterInfo" not in masked(["webgl_identity"])
    flags = emulation.native_flags(env(webgl_identity={"mode": "masked"}), frozenset(["webgl_identity"]))
    assert "--lds-webgpu-masked" not in flags  # a build without the switch gets none
    assert "--lds-webgpu-masked" not in emulation.native_flags(env(), frozenset(["webgpu_adapter_masked"]))


def test_webrtc_without_proxy_udp_is_resolve_only_with_the_relay_build():
    r = validate(env(webrtc_policy="default"), ctx(network_kind="http", build_patch={"features": ["udp_relay"]}))
    msg = next(i["message"] for i in r.issues if i["code"] == "webrtc_forced")
    assert "disable_non_proxied_udp" in msg and "resolve only" in msg and "whatever prefs" in msg


def test_local_state_turns_doh_off_and_keeps_the_rest(tmp_path):
    """The runtime merges the spec's Local State keys before launch; a browser's own Local State stays."""
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    ud = tmp_path / "ud"
    ud.mkdir()
    (ud / "Local State").write_text(json.dumps({"dns_over_https": {"mode": "secure", "templates": "https://x/q"},
                                                "browser": {"enabled_labs_experiments": []}}))  # fmt: skip
    spec = RuntimeSpec(profile_id="p", chrome_path="/x", args=[], env={}, user_data_dir=str(ud), lock_path="l",
                       log_dir=str(tmp_path), socket_path="s", status_path="st", environment={},
                       local_state={"dns_over_https": {"mode": "off"}})  # fmt: skip
    RuntimeHost(spec, install_signal_handlers=False)._apply_prefs()
    state = json.loads((ud / "Local State").read_text())
    assert state == {"dns_over_https": {"mode": "off", "templates": "https://x/q"},
                     "browser": {"enabled_labs_experiments": []}}  # fmt: skip
    no_proxy = spec.model_copy(update={"local_state": {}})
    RuntimeHost(no_proxy, install_signal_handlers=False)._apply_prefs()  # the proxy is gone: LDS's "off" goes
    state = json.loads((ud / "Local State").read_text())
    assert state["dns_over_https"] == {"templates": "https://x/q"} and not (ud / ".lds-doh-off").exists()
    (ud / "Local State").write_text(json.dumps({"dns_over_https": {"mode": "off"}}))  # the user's own choice
    RuntimeHost(no_proxy, install_signal_handlers=False)._apply_prefs()
    assert json.loads((ud / "Local State").read_text()) == {"dns_over_https": {"mode": "off"}}  # no marker: kept
    (ud / "Local State").unlink()
    RuntimeHost(no_proxy, install_signal_handlers=False)._apply_prefs()
    assert not (ud / "Local State").exists()  # no proxy: nothing written


def test_a_direct_networks_doh_templates_are_chromiums_secure_dns_and_go_with_it(tmp_path):
    """tcp_ip-4: a direct network's https:// dns_servers become Local State's secure mode; when the network loses them,
    LDS's mode and templates go (Chromium's stock DNS comes back)."""
    from lds.runtime.browser.manager import direct_doh
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    doh = direct_doh({"dns_servers": ["9.9.9.9", "https://dns.example/dns-query{?dns}", "https://b.example/q"]})
    assert doh == "https://dns.example/dns-query{?dns} https://b.example/q" and direct_doh({"dns_servers": []}) == ""
    ud = tmp_path / "ud"
    ud.mkdir()
    spec = RuntimeSpec(profile_id="p", chrome_path="/x", args=[], env={}, user_data_dir=str(ud), lock_path="l",
                       log_dir=str(tmp_path), socket_path="s", status_path="st", environment={},
                       local_state={"dns_over_https": {"mode": "secure", "templates": doh}})  # fmt: skip
    RuntimeHost(spec, install_signal_handlers=False)._apply_prefs()
    assert json.loads((ud / "Local State").read_text())["dns_over_https"] == {"mode": "secure", "templates": doh}
    RuntimeHost(spec.model_copy(update={"local_state": {}}), install_signal_handlers=False)._apply_prefs()
    assert json.loads((ud / "Local State").read_text())["dns_over_https"] == {}
    # direct DoH -> a proxy -> no network: the proxy's "off" takes LDS's templates away, the stock DNS comes back
    for local_state, left in (({"dns_over_https": {"mode": "secure", "templates": doh}}, {"mode": "secure", "templates": doh}),
                              ({"dns_over_https": {"mode": "off"}}, {"mode": "off"}), ({}, {})):  # fmt: skip
        RuntimeHost(spec.model_copy(update={"local_state": local_state}), install_signal_handlers=False)._apply_prefs()
        assert json.loads((ud / "Local State").read_text())["dns_over_https"] == left, local_state


def test_an_unparsable_local_state_is_moved_aside_not_dropped(tmp_path):
    """Chromium's state is never silently replaced: an unparsable Local State is kept as "Local State.lds-bad"."""
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    ud = tmp_path / "ud"
    ud.mkdir()
    (ud / "Local State").write_text('{"profile": {"info_cache"')
    spec = RuntimeSpec(profile_id="p", chrome_path="/x", args=[], env={}, user_data_dir=str(ud), lock_path="l",
                       log_dir=str(tmp_path), socket_path="s", status_path="st", environment={},
                       local_state={"dns_over_https": {"mode": "off"}})  # fmt: skip
    RuntimeHost(spec, install_signal_handlers=False)._apply_prefs()
    assert (ud / "Local State.lds-bad").read_text() == '{"profile": {"info_cache"'
    assert json.loads((ud / "Local State").read_text()) == {"dns_over_https": {"mode": "off"}}


def test_an_x86_identity_on_an_apple_silicon_host_is_warned_about(monkeypatch):
    """No x86 NaN, raster or audio on an Apple Silicon host; the profile says so instead."""
    from lds.services import consistency

    pc = env(client_hints={"platform": "Windows", "architecture": "x86", "bitness": "64"})
    phone = env(client_hints={"platform": "Android", "architecture": "", "mobile": True})
    monkeypatch.setattr(consistency, "host_arm64", lambda: True)
    assert codes(validate(pc, ctx())).get("x86_identity_on_arm_host") == "warning"
    assert "x86_identity_on_arm_host" not in codes(validate(phone, ctx()))
    monkeypatch.setattr(consistency, "host_arm64", lambda: False)
    assert "x86_identity_on_arm_host" not in codes(validate(pc, ctx()))
    # the UA/Client Hints mobile check stays on every host, and an identity without Client Hints is still validated
    mobile_ua = "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36"
    for arm in (True, False):
        monkeypatch.setattr(consistency, "host_arm64", lambda arm=arm: arm)
        assert codes(validate(env(user_agent=mobile_ua, client_hints={"platform": "Android", "mobile": False}),
                              ctx())).get("ch_mobile_mismatch") == "warning"  # fmt: skip
    # an x86 identity without Client Hints (a Windows platform alone) is warned about, not a crash
    assert codes(validate(env(platform="Win32"), ctx())).get("x86_identity_on_arm_host") is None
    monkeypatch.setattr(consistency, "host_arm64", lambda: True)
    assert codes(validate(env(platform="Win32"), ctx())).get("x86_identity_on_arm_host") == "warning"


def test_cpu_performance_is_chromes_class_for_the_reported_threads():
    """navigator.cpuPerformance through Chrome's own pref, the profile's class or the one Chrome gives the
    reported thread count (GetTierFromCpuInfo with an unknown model); none without a count: the host's class."""
    prefs = lambda **kw: emulation.profile_prefs(env(**kw), "allow")["cpu_performance_tier_override"]  # noqa: E731
    assert prefs() is None and prefs(cpu_performance=3, hardware_concurrency=8) == 3
    win = {"platform": "Windows", "architecture": "x86", "bitness": "64"}
    assert [prefs(hardware_concurrency=n, client_hints=win) for n in (1, 2, 4, 8, 12, 32)] == [1, 2, 2, 3, 4, 4]
    android = {"user_agent": "Mozilla/5.0 (Linux; Android 10; K) Chrome/158.0.0.0 Mobile Safari/537.36",
               "client_hints": {"platform": "Android", "mobile": True}, "mobile": True}  # fmt: skip
    assert [prefs(hardware_concurrency=n, **android) for n in (2, 8)] == [1, 3]
    mac = {"platform": "macOS", "architecture": "arm", "bitness": "64"}
    assert [prefs(hardware_concurrency=n, client_hints=mac) for n in (4, 8, 10)] == [2, 4, 4]
    r = validate(env(hardware_concurrency=2, cpu_performance=3), ctx())
    assert codes(r)["cpu_performance_impossible"] == "error"
    assert "cpu_performance_impossible" not in codes(validate(env(hardware_concurrency=8, cpu_performance=4), ctx()))
    # no count of the profile's: the page sees this host's threads, or cpu_cores' on a build that applies them
    assert codes(validate(env(cpu_performance=1), ctx(host_cpus=8)))["cpu_performance_impossible"] == "error"
    assert "cpu_performance_impossible" not in codes(validate(env(cpu_performance=4), ctx(host_cpus=16)))
    pinned = ctx(host_cpus=16, cpu_cores=2, build_patch={"features": ["swiftshader_affinity"]})
    if sys.platform.startswith("linux") or sys.platform == "win32":  # macOS: no affinity, all 16
        assert codes(validate(env(cpu_performance=4), pinned))["cpu_performance_impossible"] == "error"


def test_cpu_performance_classes_follow_the_os_and_the_cpu_architecture():
    """5-10 threads are class 4 only for an Apple M-series or an Intel Core Ultra of 8+ (GetTierFromCpuInfo);
    any other CPU there is 3, an ARM one of 2-4 threads the thread count's class."""
    impossible = lambda e, c=None: "cpu_performance_impossible" in codes(validate(env(**e), c or ctx()))  # noqa: E731
    win, mac = {"platform": "Windows", "architecture": "x86"}, {"platform": "macOS", "architecture": "arm"}
    android = {"platform": "Android", "mobile": True}
    for host in ("linux", "macos", "windows"):
        assert impossible({"hardware_concurrency": 6, "cpu_performance": 4}, ctx(host=host)), host
    assert impossible({"hardware_concurrency": 8, "cpu_performance": 4, "client_hints": android})
    assert impossible({"hardware_concurrency": 8, "cpu_performance": 4,
                       "client_hints": {"platform": "Windows", "architecture": "arm"}})  # fmt: skip
    assert impossible({"hardware_concurrency": 8, "cpu_performance": 4,
                       "client_hints": {"platform": "macOS", "architecture": "x86"}})  # no Intel Mac has a Core Ultra
    assert impossible({"hardware_concurrency": 4, "cpu_performance": 3, "client_hints": android})
    assert impossible({"hardware_concurrency": 2, "cpu_performance": 2, "client_hints": mac})
    for ch, hc, tier in ((win, 8, 4), (win, 6, 3), (mac, 8, 4), (mac, 10, 3), (android, 8, 3), (android, 4, 2),
                         (win, 4, 3), (win, 2, 2), (android, 12, 4)):  # fmt: skip
        assert not impossible({"hardware_concurrency": hc, "cpu_performance": tier, "client_hints": ch}), (ch, hc)
    # no OS of the profile's: this host's (an Apple-silicon Mac's 8 threads are 4, a Linux PC's of 6 only 3)
    assert not impossible({"hardware_concurrency": 8, "cpu_performance": 4}, ctx(host="macos"))
    assert impossible({"cpu_performance": 4}, ctx(host="linux", host_cpus=6))


def test_cpu_performance_without_an_os_is_this_machines_class(monkeypatch):
    """a profile that declares no OS presents this machine's (gpu.profile_os, as raster_arch): on an
    Apple-silicon Mac 8 and 10 threads are class 4, as Chrome there reports; an Intel Mac identity's stay 3."""
    from types import SimpleNamespace

    from lds.runtime.browser import gpu

    prefs = lambda **kw: emulation.profile_prefs(env(**kw), "allow")["cpu_performance_tier_override"]  # noqa: E731
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="darwin"))
    assert [prefs(hardware_concurrency=n) for n in (2, 8, 10)] == [1, 4, 4]
    assert emulation.raster_arch(env(hardware_concurrency=8)) == "arm64"  # the class LDS renders as
    assert prefs(hardware_concurrency=8, client_hints={"platform": "macOS", "architecture": "x86"}) == 3
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="linux"))
    assert [prefs(hardware_concurrency=n) for n in (2, 8)] == [2, 3]


@pytest.mark.parametrize(
    ("tag", "mac", "win"),
    [
        ("en-US", 9, 6),
        ("en-GB", 6, 6),
        ("ru-RU", 6, 6),
        *((tag, 10, 10) for tag in ("ar", "fa", "ja", "ko", "th")),
        ("zh-CN", 12, 12),
        ("zh-TW", 12, 12),
    ],
)
def test_logical_font_minimum_uses_the_chrome_locale(tag, mac, win):
    for platform, size in (("macOS", mac), ("Windows", win), ("Android", 6), ("Linux", None)):
        e = env(client_hints={"platform": platform}, languages=["en-US"], locale=tag)
        prefs = emulation.profile_prefs(e, "block")
        assert prefs["webkit"]["webprefs"]["minimum_logical_font_size"] == size


@pytest.mark.parametrize(("ram", "limit"), [(1024, 3), (1025, 10), (8192, 82), (12288, 123)])
def test_android_stack_image_limit_and_subframe_settings(ram, limit):
    e = env(client_hints={"platform": "Android"}, physical_memory=ram, js_arm64_frames=True)
    flags = emulation.chromium_flags(e)
    assert [f for f in flags if f.startswith("--js-flags=")] == [
        "--js-flags=--stack-size=952 --lds-arm64-frames --wasm-stack-switching-stack-size=952"
    ]
    assert f"--max-decoded-image-size-mb={limit}" in flags
    assert sum("forceAndroidOverlayScrollbar=true" in f for f in flags) == 1
    table = {"Linux": [], "Android": ["UseLowQualityInterpolation"]}
    assert "UseLowQualityInterpolation" in emulation.blink_features(e, table, frozenset())[0]
    desktop = env(client_hints={"platform": "Windows"}, physical_memory=ram)
    assert not any(
        "forceAndroidOverlay" in f or "max-decoded-image" in f or "stack-size" in f
        for f in emulation.chromium_flags(desktop)
    )
    assert "UseLowQualityInterpolation" not in emulation.blink_features(desktop, table, frozenset())[0]


def test_mac_power_and_frame_flags_share_one_v8_switch(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    e = env(client_hints={"platform": "macOS"}, js_stack_kb=979, js_arm64_frames=True)
    assert [f for f in emulation.chromium_flags(e) if f.startswith("--js-flags=")] == [
        "--js-flags=--stack-size=979 --lds-arm64-frames --no-use-std-math-pow"
    ]
