"""WebAudio of the device class (patch 0034, --lds-audio-arch) and the device's AudioContext.baseLatency (the stock
--audio-buffer-size) for every profile: derived from the identity and the snapshot, passed only on a build with the
feature and a CPU with the instructions, reported with mechanism and accuracy, checked against the session. The browser
side: tests/integration/test_native_audio_arch.py."""

import pytest

from lds.devicelab.report import build_report
from lds.devicelab.resolve import APPLIED_REASON, resolve
from lds.runtime.browser import emulation
from lds.schemas.environment import AudioOutput, BrowserEnvironmentConfig, ClientHints
from lds.services.consistency import Context, validate
from tests.unit.test_device_accuracy import host, profile, rows_of, session_doc, snap
from tests.unit.test_raster_arch import ANDROID_UA, IPHONE_UA, MAC_UA, WIN_UA

AUDIO = frozenset({"audio_arch", "libm_bionic", "libm_bionic_math", "audio_arch_apple", "libm_cr"})
MAC_ARM = {"user_agent": MAC_UA, "client_hints": ClientHints(platform="macOS", architecture="arm")}
AVX = frozenset({"avx", "fma", "sse4_1", "avx2"})


@pytest.fixture(autouse=True)
def cpu(monkeypatch):
    flags = {"value": AVX}
    monkeypatch.setattr(emulation, "host_cpu_flags", lambda: flags["value"])
    return flags


def env(**kw) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig(**kw)


@pytest.mark.parametrize(
    ("kw", "arch"),
    [
        ({"user_agent": ANDROID_UA}, "arm64"),
        ({"client_hints": ClientHints(platform="Android", mobile=True)}, "arm64"),
        ({"user_agent": IPHONE_UA}, None),  # Safari's WebAudio is WebKit's
        (MAC_ARM, "arm64-apple"),  # arm64's paths with the Mac's Biquad (patch 0056)
        ({"user_agent": MAC_UA, "client_hints": ClientHints(platform="macOS", architecture="x86")}, "x64-avx"),
        ({"user_agent": WIN_UA}, "x64-avx"),
        ({"user_agent": WIN_UA, "client_hints": ClientHints(platform="Windows", architecture="arm")}, "arm64"),
        ({}, "x64-avx"),  # the build's own Linux identity
        ({"user_agent": WIN_UA, "audio_arch": "x64-sse41"}, "x64-sse41"),  # the profile's choice
    ],
)
def test_every_identity_gets_its_device_class(kw, arch, linux_gpu_host):  # {}: a Linux host's own
    e = env(**kw)
    assert emulation.audio_arch(e) == arch
    flags = emulation.native_flags(e, AUDIO)
    assert (f"--lds-audio-arch={arch}" in flags) == (arch is not None)
    assert not any(f.startswith("--lds-audio-arch") for f in emulation.native_flags(e, frozenset()))


def test_a_mac_gets_its_biquad_and_core_math_and_windows_keeps_glibc():
    """Patch 0056: an Apple Silicon Mac runs arm64-apple with CORE-MATH's float functions for Apple's libm; a
    build without the features passes neither (arm64 alone would be an Android device's output); Windows keeps glibc,
    whose log2f and exp2f UCRT shares."""
    mac = emulation.native_flags(env(**MAC_ARM), AUDIO)
    assert {"--lds-audio-arch=arm64-apple", "--lds-libm=cr"} <= set(mac)
    old = emulation.native_flags(env(**MAC_ARM), frozenset({"audio_arch", "libm_bionic", "libm_bionic_math"}))
    assert not any(f.startswith(("--lds-audio-arch", "--lds-libm")) for f in old)
    assert emulation.libm(env(user_agent=WIN_UA)) is None
    assert not any(f.startswith("--lds-libm") for f in emulation.native_flags(env(user_agent=WIN_UA), AUDIO))


def test_a_cpu_without_avx_keeps_the_hosts_x86_paths_and_arm64_runs_anywhere(cpu):
    cpu["value"] = frozenset({"sse4_1"})
    assert not any(f.startswith("--lds-audio-arch") for f in emulation.native_flags(env(user_agent=WIN_UA), AUDIO))
    assert "--lds-audio-arch=x64-sse41" in emulation.native_flags(env(audio_arch="x64-sse41"), AUDIO)
    cpu["value"] = frozenset()
    assert "--lds-audio-arch=arm64" in emulation.native_flags(env(user_agent=ANDROID_UA), AUDIO)  # the model
    assert {"--lds-audio-arch=arm64-apple", "--lds-libm=cr"} <= set(emulation.native_flags(env(**MAC_ARM), AUDIO))


def ctx(features=AUDIO) -> Context:
    return Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                   build_patch={"features": sorted(features)})  # fmt: skip


def test_rows_say_the_mechanism_and_the_accuracy(cpu):
    android = validate(env(user_agent=ANDROID_UA), ctx())
    assert (android.params["audio_arch"], android.accuracy["audio_arch"]) == ("NATIVE (LDS patch)", "class")
    assert {i["code"]: i["level"] for i in android.issues}["audio_arch"] == "info"
    no_math = validate(env(user_agent=ANDROID_UA), ctx(frozenset({"audio_arch", "libm_bionic"})))
    assert no_math.accuracy["audio_arch"] == "plausible"  # exp, powf and log10f stay glibc's
    mac = validate(env(**MAC_ARM), ctx())
    assert mac.accuracy["audio_arch"] == "plausible"  # vDSP's sums and Apple's libm do not run here
    assert (mac.params["libm"], mac.accuracy["libm"]) == ("NATIVE (LDS patch)", "plausible")  # CORE-MATH stands in
    assert "arm64-apple" in {i["code"]: i["message"] for i in mac.issues}["audio_arch"]
    no_apple = validate(env(**MAC_ARM), ctx(frozenset({"audio_arch", "libm_bionic"})))
    assert (no_apple.params["audio_arch"], no_apple.params["libm"]) == ("UNSUPPORTED", "UNSUPPORTED")
    assert {i["code"] for i in no_apple.issues} >= {"audio_arch_unsupported", "libm_unsupported"}
    assert validate(env(user_agent=WIN_UA), ctx()).accuracy["audio_arch"] == "plausible"  # Microsoft's libm
    assert validate(env(), ctx()).accuracy["audio_arch"] == "class"  # Linux on x86-64: its own code and glibc
    assert "audio_arch" not in validate(env(user_agent=IPHONE_UA), ctx()).params
    old = validate(env(user_agent=ANDROID_UA), ctx(frozenset()))
    assert old.params["audio_arch"] == "UNSUPPORTED" and "audio_arch" not in old.accuracy
    assert {i["code"] for i in old.issues} >= {"audio_arch_unsupported"}
    cpu["value"] = frozenset({"sse4_1"})
    win = validate(env(user_agent=WIN_UA), ctx())
    assert win.params["audio_arch"] == "UNAVAILABLE" and {i["code"] for i in win.issues} >= {"audio_arch_unavailable"}


def test_the_buffer_size_reaches_chromium():
    e = env(audio_output=AudioOutput(sample_rate=48000, channels=2, buffer_frames=240))
    assert "--audio-buffer-size=240" in emulation.chromium_flags(e)
    assert not any(f.startswith("--audio-buffer-size") for f in emulation.chromium_flags(
        env(audio_output=AudioOutput(sample_rate=48000, channels=2))))  # fmt: skip


def test_base_latency_is_the_devices_buffer_and_the_session_is_checked():
    """The Pixel 9a's 0.005 at 48 kHz is a buffer of 240 frames; the plan applies it with the audio output, the
    report compares the session's baseLatency with it."""
    doc = snap("android_chrome", audio__base_latency=0.005, audio__sample_rate=48000)
    r = resolve(profile(), {"s1": doc}, host(features=tuple(AUDIO)))
    assert r.env is not None and r.env.audio_output == AudioOutput(sample_rate=48000, channels=2, buffer_frames=240)
    row = rows_of(r)["audio.base_latency"]
    assert (row.plan, row.requested, row.mechanism, row.accuracy) == ("APPLY", 0.005, "NATIVE", "bit_exact")
    rep = {x["parameter"]: x for x in build_report(r.rows, doc, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["audio.base_latency"]["result"] == "APPLIED"
    own = session_doc(doc, audio__base_latency=512 / 48000)  # PulseAudio's own buffer
    rep = {x["parameter"]: x for x in build_report(r.rows, own, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["audio.base_latency"]["result"] == "MISMATCH"
    odd = rows_of(resolve(profile(), {"s1": snap("android_chrome", audio__base_latency=0.0051234)},
                          host(features=tuple(AUDIO))))  # fmt: skip
    assert odd["audio.base_latency"].plan == "INFO" and "no buffer" in odd["audio.base_latency"].reason
    gone = rows_of(resolve(profile(), {"s1": snap("android_chrome", audio__base_latency=None)},
                           host(features=tuple(AUDIO))))  # fmt: skip
    assert gone["audio.base_latency"].plan == "NOT_REQUESTED"


def test_offline_audio_rows_apply_the_device_class():
    """An Android device's offline_render_hash and compressor_sum rows are applied (--lds-audio-arch=arm64 with
    --lds-libm=bionic) and compared with the session; a profile with noise does not compare them."""
    doc = snap("android_chrome")
    r = resolve(profile(), {"s1": doc}, host(features=tuple(AUDIO)))
    planned = rows_of(r)
    for p in ("audio.offline_render_hash", "audio.compressor_sum"):
        row = planned[p]
        assert (row.plan, row.mechanism, row.accuracy, row.reason) == (
            "APPLY", "NATIVE (LDS patch)", "class", APPLIED_REASON["audio_arch"]), p  # fmt: skip
    assert r.env is not None and {"--lds-audio-arch=arm64", "--lds-libm=bionic"} <= set(
        emulation.native_flags(r.env, AUDIO)
    )
    host_like = session_doc(doc, audio__offline_render_hash="0" * 64, audio__compressor_sum=124.04347776696522)
    rep = {x["parameter"]: x for x in build_report(r.rows, host_like, r.env, "157.0.8103.78", None, None)["rows"]}
    assert {rep[p]["result"] for p in ("audio.offline_render_hash", "audio.compressor_sum")} == {"MISMATCH"}
    mac = rows_of(resolve(profile(), {"s1": snap("macos_safari_m1")}, host(features=tuple(AUDIO))))
    assert mac["audio.offline_render_hash"].plan == "INFO"  # Safari's WebAudio: nothing of Blink's applies


MAC_CHROME_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"


def test_mac_and_windows_rows_are_applied_but_plausible():
    """A Chrome Mac's offline audio rows apply arm64-apple and CORE-MATH and say why they stay plausible (vDSP's
    convolver sums, Apple's last bits); a Windows Chrome's say UCRT's libm is Microsoft's."""
    doc = snap("macos_safari_m1", platform__user_agent=MAC_CHROME_UA, platform__vendor="Google Inc.",
               platform__architecture="arm", browser__family="chrome", browser__engine="blink",
               browser__version="157.0.8103.78")  # fmt: skip
    r = resolve(profile(), {"s1": doc}, host(features=tuple(AUDIO)))
    assert r.env is not None and {"--lds-audio-arch=arm64-apple", "--lds-libm=cr"} <= set(
        emulation.native_flags(r.env, AUDIO)
    )
    for p in ("audio.offline_render_hash", "audio.compressor_sum"):
        row = rows_of(r)[p]
        assert (row.plan, row.accuracy) == ("APPLY", "plausible") and "arm64-apple" in row.reason, p
        assert "vDSP_zvmul" in row.reason, p
    # not bit-exact by design (vDSP, Apple's libm): a differing hash is INFO with the reason, an equal one APPLIED
    seen = session_doc(doc, audio__offline_render_hash="0" * 64)
    rep = {x["parameter"]: x for x in build_report(r.rows, seen, r.env, "157.0.8103.78", None, None)["rows"]}
    row = rep["audio.offline_render_hash"]
    assert row["result"] == "INFO" and "vDSP_zvmul" in row["reason"] and "differs, as a plausible" in row["reason"]
    same = session_doc(doc, audio__offline_render_hash=doc.value("audio", "offline_render_hash"))
    rep = {x["parameter"]: x for x in build_report(r.rows, same, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["audio.offline_render_hash"]["result"] == "APPLIED"
    win = rows_of(resolve(profile(), {"s1": snap("windows_chrome_nvidia")}, host(features=tuple(AUDIO))))
    row = win["audio.offline_render_hash"]
    assert (row.plan, row.accuracy) == ("APPLY", "plausible") and "UCRT" in row.reason


def test_an_android_audio_hash_this_chromium_does_not_produce_is_unsupported():
    """An earlier Chromium generation's offline audio is not this build's Android class."""
    from lds.devicelab.resolve import ANDROID_AUDIO_HASH, ANDROID_AUDIO_MASKED, ANDROID_CLASS_REASON

    same = rows_of(resolve(profile(), {"s1": snap("android_chrome")}, host(features=tuple(AUDIO))))
    assert same["audio.offline_render_hash"].plan == "APPLY"
    assert same["audio.offline_render_hash"].source == ANDROID_AUDIO_HASH
    other = snap(
        "android_chrome",
        audio__offline_render_hash="3806457b7d9a838b66ba5e1801ea54e5b3c96850888ca4ff7aefc34433fd454a",
        audio__compressor_sum=124.08075643483608,
        audio__offline_render_masked="71416a11b1be48938537ae4ab772b6c7066a63d454a477662e3d2fb7b9f0d0d4",
    )
    by = rows_of(resolve(profile(), {"s1": other}, host(features=tuple(AUDIO))))
    assert (by["audio.offline_render_hash"].plan, by["audio.offline_render_hash"].reason) == (
        "UNSUPPORTED",
        ANDROID_CLASS_REASON,
    )
    assert (by["audio.compressor_sum"].plan, by["audio.compressor_sum"].reason) == ("UNSUPPORTED", ANDROID_CLASS_REASON)
    assert by["audio.offline_render_masked"].source != ANDROID_AUDIO_MASKED
    assert (by["audio.offline_render_masked"].plan, by["audio.offline_render_masked"].reason) == (
        "UNSUPPORTED",
        ANDROID_CLASS_REASON,
    )
