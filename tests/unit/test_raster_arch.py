"""The device class's CPU raster code paths (patch 0031, --lds-raster-arch) and C library (patch 0032, --lds-libm) of
every profile: derived from the identity, passed only on a build with the feature and a CPU with the instructions,
reported with mechanism and accuracy. The browser side: tests/integration/test_native_raster_arch.py."""

import pytest

from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig, ClientHints
from lds.services.consistency import Context, validate

ANDROID_UA = "Mozilla/5.0 (Linux; Android 14; Pixel 9a) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile Safari/537.36"
MAC_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
WIN_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)
IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1"
BOTH = frozenset({"raster_arch", "libm_bionic"})
V4 = frozenset({"avx2", "fma", "bmi1", "bmi2", "f16c", "avx512f", "avx512dq", "avx512cd", "avx512bw", "avx512vl"})


def env(**kw) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig(**kw)


@pytest.fixture(autouse=True)
def cpu(monkeypatch):
    """An x86-64 host with x86-64-v4; a test narrows it."""
    flags = {"value": V4}
    monkeypatch.setattr(emulation, "host_cpu_flags", lambda: flags["value"])
    monkeypatch.setattr(emulation.platform, "machine", lambda: "x86_64")
    return flags


@pytest.mark.parametrize(
    ("kw", "arch", "libm"),
    [
        ({"user_agent": ANDROID_UA}, "arm64", "bionic"),
        ({"client_hints": ClientHints(platform="Android", mobile=True)}, "arm64", "bionic"),
        ({"user_agent": IPHONE_UA}, "arm64", None),
        # a Mac's libm: CORE-MATH's float functions stand in for it (patch 0056)
        ({"user_agent": MAC_UA, "client_hints": ClientHints(platform="macOS", architecture="arm")}, "arm64", "cr"),
        ({"user_agent": MAC_UA}, "arm64", "cr"),  # Safari names no architecture: Apple Silicon, as most Macs
        ({"user_agent": MAC_UA, "client_hints": ClientHints(platform="macOS", architecture="x86")}, "x64-ml3", "cr"),
        ({"user_agent": WIN_UA}, "x64-ml3", None),
        ({"user_agent": WIN_UA, "client_hints": ClientHints(platform="Windows", architecture="arm")}, "arm64", None),
        ({}, "x64-ml3", None),  # the build's own Linux identity
        ({"user_agent": WIN_UA, "raster_arch": "x64-ml4"}, "x64-ml4", None),  # the profile's choice
        ({"user_agent": WIN_UA, "libm": "bionic"}, "x64-ml3", "bionic"),
    ],
)
def test_every_identity_gets_its_device_class(kw, arch, libm, linux_gpu_host):  # {}: a Linux host's own
    e = env(**kw)
    assert (emulation.raster_arch(e), emulation.libm(e)) == (arch, libm)
    flags = emulation.native_flags(e, BOTH)
    assert f"--lds-raster-arch={arch}" in flags
    assert ("--lds-libm=bionic" in flags) == (libm == "bionic")
    assert not any(f.startswith(("--lds-raster-arch", "--lds-libm")) for f in emulation.native_flags(e, frozenset()))


def ctx(features=BOTH) -> Context:
    return Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                   build_patch={"features": sorted(features)})  # fmt: skip


def codes(r) -> dict[str, str]:
    return {i["code"]: i["level"] for i in r.issues}


def test_rows_say_the_mechanism_and_the_class():
    r = validate(env(user_agent=ANDROID_UA), ctx())
    assert (r.params["raster_arch"], r.params["libm"]) == ("NATIVE (LDS patch)", "NATIVE (LDS patch)")
    assert (r.accuracy["raster_arch"], r.accuracy["libm"]) == ("class", "class")
    assert codes(r)["raster_arch"] == "info" and codes(r)["libm"] == "info"
    desktop = validate(env(user_agent=WIN_UA), ctx())
    assert desktop.params["raster_arch"] == "NATIVE (LDS patch)" and "libm" not in desktop.params
    safari = validate(env(user_agent=IPHONE_UA), ctx())
    assert safari.accuracy["raster_arch"] == "plausible"  # Safari draws with CoreGraphics, not Skia


def test_a_build_or_cpu_without_it_keeps_the_hosts_code_paths(cpu):
    r = validate(env(user_agent=ANDROID_UA), ctx(frozenset()))
    assert (r.params["raster_arch"], r.params["libm"]) == ("UNSUPPORTED", "UNSUPPORTED")
    assert codes(r)["raster_arch_unsupported"] == codes(r)["libm_unsupported"] == "warning"
    assert "raster_arch" not in r.accuracy
    cpu["value"] = frozenset({"avx2", "fma", "bmi1", "bmi2", "f16c"})  # x86-64-v3, no AVX-512
    ml4 = validate(env(raster_arch="x64-ml4"), ctx())
    assert ml4.params["raster_arch"] == "UNAVAILABLE" and codes(ml4)["raster_arch_unavailable"] == "warning"
    assert not any(f.startswith("--lds-raster-arch") for f in emulation.native_flags(env(raster_arch="x64-ml4"), BOTH))
    cpu["value"] = frozenset({"sse4_2"})  # no FMA: neither the arm64 model nor bionic's libm
    old = validate(env(user_agent=ANDROID_UA), ctx())
    assert (old.params["raster_arch"], old.params["libm"]) == ("UNAVAILABLE", "UNAVAILABLE")
    assert emulation.native_flags(env(user_agent=ANDROID_UA), BOTH) == ["--disable-accelerated-2d-canvas"]


def test_an_arm64_host_runs_the_arm64_class_as_its_own_code_paths(cpu, monkeypatch):
    """An Apple Silicon Mac (no x86 flags): arm64's paths are the host's, an x86 class stays out of reach."""
    monkeypatch.setattr(emulation.platform, "machine", lambda: "arm64")
    cpu["value"] = frozenset()
    assert emulation.cpu_missing("arm64", emulation.RASTER_CPU) == []
    assert emulation.cpu_missing("x64-ml3", emulation.RASTER_CPU) == list(emulation.RASTER_CPU["x64-ml3"])


def test_x64_ml4_runs_without_avx512_on_a_build_with_its_model(cpu):
    """Patch 0074 models AVX-512 on x86-64-v3: such a build passes --lds-raster-arch=x64-ml4 on a CPU without AVX-512
    (it draws what the instructions draw); a build without it keeps the CPU's own there."""
    cpu["value"] = frozenset(emulation.RASTER_CPU["x64-ml3"])  # AVX2 and FMA, no AVX-512
    ml4 = env(raster_arch="x64-ml4")
    assert emulation.cpu_missing("x64-ml4", emulation.raster_cpu(BOTH)) == list(emulation.RASTER_CPU["x64-ml4"])
    assert emulation.cpu_missing("x64-ml4", emulation.raster_cpu(BOTH | {"raster_ml4_model"})) == []
    assert not any(f.startswith("--lds-raster-arch") for f in emulation.native_flags(ml4, BOTH))
    assert "--lds-raster-arch=x64-ml4" in emulation.native_flags(ml4, BOTH | {"raster_ml4_model"})


def test_device_lab_draws_with_the_class_the_capture_shows():
    """A capture whose CPU canvas is another class's output on this build (the registration probe, gpu.raster_probe):
    an AVX-512 computer draws with x64-ml4, the launch passes it; its identity's own class or no probe changes
    nothing."""
    import dataclasses

    from lds.devicelab.resolve import resolve
    from tests.unit.test_device_accuracy import host, profile, rows_of, snap

    keys = ("geometry", "blend", "readback")
    probe = {a: dict.fromkeys(keys, c * 64) for a, c in zip(emulation.RASTER_CPU, "abc", strict=True)}
    on = dataclasses.replace(host(features=("raster_arch",)), webgl_host={"gpu.raster": probe})
    for arch, want in (("x64-ml4", "x64-ml4"), ("x64-ml3", None)):
        doc = snap("windows_chrome_nvidia", render__canvas_cpu=probe[arch])
        r = resolve(profile(), {"s1": doc}, on)
        row = rows_of(r)["render.canvas_cpu"]
        assert r.env is not None and r.env.raster_arch == want and row.requested == probe[arch], (arch, row)
        assert (f"{arch}: the class whose output" in row.reason) == bool(want), row.reason
        assert f"--lds-raster-arch={arch}" in emulation.native_flags(r.env, BOTH)
    other = snap("windows_chrome_nvidia", render__canvas_cpu=dict.fromkeys(keys, "d" * 64))
    for h in (on, host(features=("raster_arch",))):  # another output, or no probe: the identity's class
        r = resolve(profile(), {"s1": other}, h)
        assert r.env is not None and r.env.raster_arch is None
    # another output than every class this host runs (the probe has none of a CPU without AVX-512's x64-ml4): the
    # identity's class would only draw another value, so the plan says so instead of applying it
    row = rows_of(resolve(profile(), {"s1": other}, on))["render.canvas_cpu"]
    assert row.plan == "UNSUPPORTED" and "none of the raster classes this host runs" in row.reason, row
    assert rows_of(resolve(profile(), {"s1": other}, host(features=("raster_arch",))))["render.canvas_cpu"].plan == "APPLY"


def test_device_lab_picks_the_vendor_whose_estimates_the_capture_shows():
    """With patch 0071 the probe also draws x64-ml3 with each vendor's reciprocal estimates: a capture equal to one of
    them gets that vendor (on any host, not this one's own); one both vendors draw alike gets none."""
    import dataclasses

    from lds.devicelab.resolve import resolve
    from tests.unit.test_device_accuracy import host, profile, rows_of, snap

    keys = ("geometry", "blend", "readback")
    probe = {"x64-ml3": dict.fromkeys(keys, "a" * 64), "x64-ml3+amd": dict.fromkeys(keys, "a" * 64),
             "x64-ml3+intel": dict.fromkeys(keys, "b" * 64), "x64-ml4": dict.fromkeys(keys, "c" * 64)}  # fmt: skip
    on = dataclasses.replace(host(features=("raster_arch", "raster_vendor")), webgl_host={"gpu.raster": probe})
    for seen, vendor in (("b", "intel"), ("a", "amd")):
        r = resolve(profile(), {"s1": snap("windows_chrome_nvidia", render__canvas_cpu=dict.fromkeys(keys, seen * 64))}, on)
        assert r.env is not None and r.env.raster_arch is None and emulation.raster_vendor(r.env) == vendor
        name = "Intel" if vendor == "intel" else "AMD"
        assert f"x64-ml3 with {name}'s estimates: the class whose output" in rows_of(r)["render.canvas_cpu"].reason
        assert f"--lds-raster-vendor={vendor}" in emulation.native_flags(r.env, frozenset({"raster_arch", "raster_vendor"}))
    alike = {**probe, "x64-ml3+intel": dict.fromkeys(keys, "a" * 64)}
    r = resolve(profile(), {"s1": snap("windows_chrome_nvidia", render__canvas_cpu=dict.fromkeys(keys, "a" * 64))},
                dataclasses.replace(on, webgl_host={"gpu.raster": alike}))  # fmt: skip
    assert r.env is not None and r.env.raster_vendor is None


def test_an_intel_mac_draws_with_intels_estimates():
    """Every x86 Mac is Intel's: its profile computes Intel's reciprocal estimates on any host (patch 0071); a profile
    names its vendor; arm64 has no x86 estimates; a build without the patch warns."""
    from lds.schemas.environment import ClientHints

    x86_mac = env(user_agent=MAC_UA, client_hints=ClientHints(platform="macOS", architecture="x86"))
    vendor = frozenset({"raster_arch", "raster_vendor"})
    assert emulation.raster_vendor(x86_mac) == "intel"
    assert "--lds-raster-vendor=intel" in emulation.native_flags(x86_mac, vendor)
    assert emulation.raster_vendor(env(user_agent=WIN_UA)) == "intel"  # never this host's own: alike on every host
    assert emulation.raster_vendor(env(user_agent=WIN_UA, raster_vendor="amd")) == "amd"
    assert emulation.raster_vendor(env(user_agent=ANDROID_UA, raster_vendor="amd")) is None
    r = validate(x86_mac, ctx(vendor))
    assert r.params["raster_vendor"] == "NATIVE (LDS patch)" and r.accuracy["raster_vendor"] == "bit_exact"
    assert "are Intel's (patch 0071)" in next(i["message"] for i in r.issues if i["code"] == "raster_arch")
    old = validate(x86_mac, ctx(BOTH))
    assert old.params["raster_vendor"] == "UNSUPPORTED" and "raster_vendor_unsupported" in codes(old)
    assert not any(f.startswith("--lds-raster-vendor") for f in emulation.native_flags(x86_mac, BOTH))


def test_an_arm64_host_says_nothing_of_x86_estimates(cpu, monkeypatch):
    """On an Apple Silicon Mac an x86 identity's raster class is unavailable (raster_arch_unavailable); its
    macOS build has no raster_vendor (mac/manifest.py), and no warning says x86-64 code paths use this CPU's estimates:
    none runs here."""
    from lds.schemas.environment import ClientHints

    monkeypatch.setattr(emulation.platform, "machine", lambda: "arm64")
    cpu["value"] = frozenset()
    x86_mac = env(user_agent=MAC_UA, client_hints=ClientHints(platform="macOS", architecture="x86"))
    for identity in (x86_mac, env(user_agent=WIN_UA)):
        r = validate(identity, ctx(BOTH))
        assert r.params["raster_arch"] == "UNAVAILABLE" and "raster_arch_unavailable" in codes(r)
        assert "raster_vendor" not in r.params and "raster_vendor_unsupported" not in codes(r)
