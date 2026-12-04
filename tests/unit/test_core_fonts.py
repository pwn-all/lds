"""An OS's core fonts, host-aware.

A canvas font check draws each core family of the platform into a canvas and keeps one family per distinct picture;
every Windows 10/11 install has every Windows core family, every Mac every required Mac family, and a set without
them reads as another OS's or an altered one. The CPU architecture plays no part: a Mac identity on an x86 host with
the Mac's fonts passes."""

from pathlib import Path

import pytest

from lds.devicelab.resolve import resolve
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services import font_presets as fp
from lds.services.consistency import Context, validate
from tests.unit.test_device_accuracy import host, profile, snap
from tests.unit.test_raster_arch import MAC_UA, WIN_UA

WIN = list(fp.CORE_FONTS["windows"])
MAC = list(fp.CORE_FONTS["macos"])


def test_the_presets_name_every_core_family():
    """With the OS's own font files in the library a template profile passes: its preset names each family."""
    for os_name, preset in (("windows", "windows-11"), ("macos", "macos")):
        families = {f.casefold() for f in next(p["families"] for p in fp.PRESETS if p["id"] == preset)}
        assert {f.casefold() for f in fp.CORE_FONTS_REQUIRED[os_name]} <= families, os_name
    assert fp.CORE_FONTS_REQUIRED["windows"] == set(WIN) and fp.CORE_FONTS_REQUIRED["macos"] < set(MAC)


def test_the_gap_is_what_the_canvas_probe_cannot_tell_apart():
    assert fp.core_font_gap("windows", WIN, set(WIN)) == []  # the OS's own files
    assert fp.core_font_gap("windows", WIN, set()) == WIN  # none at all: every family missing
    assert fp.core_font_gap("windows", WIN, {*WIN, "Carlito"} - {"Calibri"}) == []  # Calibri's metric twin
    # a family drawn by another's font (Candara and Corbel by the set's own Calibri, never the host's DejaVu Sans) is
    # not found after it
    assert fp.core_font_gap("windows", WIN, {*WIN, "DejaVu Sans"} - {"Candara", "Corbel"}) == ["Candara", "Corbel"]
    assert fp.core_font_gap("windows", [f for f in WIN if f != "Ebrima"], set(WIN)) == ["Ebrima"]  # not in the set
    assert fp.core_font_gap("macos", MAC, set(MAC) - {"Al Bayan"}) == []  # a family the check does not require
    assert fp.core_font_gap("macos", MAC, set(MAC) - {"Menlo"}) == ["Menlo"]
    assert fp.core_font_gap("linux", ["DejaVu Sans"], set()) == []  # no list for the OS


def issues(env: BrowserEnvironmentConfig, families: set[str] | None) -> dict[str, str]:
    ctx = Context(runtime="chromium", isolation="process", build_version="158.0.8127.88",
                  build_patch={"features": ["user_agent", "font_platform"]}, host="linux",
                  font_families=None if families is None else frozenset(families))  # fmt: skip
    return {i["code"]: i["message"] for i in validate(env, ctx).issues}


def test_a_template_identity_of_another_os_is_warned_of_its_core_fonts(monkeypatch):
    monkeypatch.setattr(fp, "HOST_OS", "linux")
    here = {"DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono", "Liberation Sans", "Liberation Serif"}
    mac = issues(BrowserEnvironmentConfig(user_agent=MAC_UA), here)["core_fonts"]
    assert "no Mac has" in mac and "every Mac has" in mac and "CPU architecture plays no part" in mac
    assert "import-system" in mac
    win = issues(BrowserEnvironmentConfig(user_agent=WIN_UA), here)["core_fonts"]
    assert "no Windows install has" in win and "55 of the 55" not in win and "of the 55" in win
    assert "core_fonts" not in issues(BrowserEnvironmentConfig(user_agent=MAC_UA), here | set(MAC))
    assert "core_fonts" not in issues(BrowserEnvironmentConfig(user_agent=MAC_UA), None)  # not looked up
    monkeypatch.setattr(fp, "HOST_OS", "windows")  # this host's own OS: its own fonts, nothing to check
    assert "core_fonts" not in issues(BrowserEnvironmentConfig(user_agent=WIN_UA), here)


def test_an_intel_mac_identity_takes_the_x86_class_and_says_so():
    """The class path an Intel Mac's capture would take (UA-CH architecture x86): x86-64 raster, audio and NaN, which an
    x86 host runs natively, with an honest audio row (no Apple Silicon NEON, no vDSP Biquad); Apple Silicon keeps its."""
    from lds.devicelab.resolve import audio_plausible
    from lds.runtime.browser import emulation
    from lds.schemas.environment import ClientHints

    intel = BrowserEnvironmentConfig(user_agent=MAC_UA, client_hints=ClientHints(platform="macOS", architecture="x86"))
    arm = BrowserEnvironmentConfig(user_agent=MAC_UA, client_hints=ClientHints(platform="macOS", architecture="arm"))
    assert (emulation.raster_arch(intel), emulation.audio_arch(intel)) == ("x64-ml3", "x64-avx")
    assert (emulation.raster_arch(arm), emulation.audio_arch(arm)) == ("arm64", "arm64-apple")
    assert "Intel Mac" in audio_plausible(intel) and "NEON" not in audio_plausible(intel)
    assert "Apple Silicon's NEON" in audio_plausible(arm) and "not published" in audio_plausible(arm)
    # a build with patch 0116 models vDSP's sums: what still differs is Apple's exp10f and log10f
    vdsp = audio_plausible(arm, frozenset({"audio_vdsp_apple"}))
    assert "0116" in vdsp and "exp10f" in vdsp and "not published" not in vdsp
    assert audio_plausible(intel, frozenset({"audio_vdsp_apple"})) == audio_plausible(intel)  # Apple Silicon only
    # and with patch 0118 macOS's exp10f and log10f: the capture page's graph is the Mac's, other graphs plausible
    apple = audio_plausible(arm, frozenset({"audio_vdsp_apple", "libm_apple"}))
    assert "0118" in apple and "capture page's graph" in apple and "not correctly rounded" not in apple


@pytest.mark.parametrize("library", [set(), set(WIN)])
def test_device_lab_warns_of_a_windows_device_whose_fonts_the_library_lacks(library):
    h = host()
    h.library_families = library  # a device of another OS takes the library's fonts alone
    doc = snap("windows_chrome_nvidia", fonts__families=WIN)  # a capture that names every family of the check
    codes = {i.code: i for i in resolve(profile(), {"s1": doc}, h).issues}
    if library:
        assert "core_fonts" not in codes
    else:
        issue = codes["core_fonts"]
        assert issue.severity == "warning" and "no Windows install has" in issue.message and "import-system" in issue.hint


async def test_the_librarys_named_instances_count_as_their_directwrite_families(monkeypatch, tmp_path):
    """Linux with Windows 11's fonts in the library: SitkaVF.ttf's "Sitka Small" is a family (manager's library
    instance rules), so core_fonts must not list it missing: the library's named instances count by the name
    DirectWrite gives them."""
    from lds.devicelab import fonts

    (tmp_path / "SitkaVF.ttf").write_bytes(b"x")
    lines = {"%{family}\n": "Sitka,Sitka Text\n", "%{file}|%{family}|%{style}|%{namedinstance}\n":
             f"{tmp_path}/SitkaVF.ttf|Sitka,Sitka Text|Small|True\n"}  # fc-query's lines of the real file  # fmt: skip

    async def run(*argv, env=None):
        return 0, lines[argv[2]] if argv[0] == "fc-query" else ""

    monkeypatch.setattr(fonts, "_run", run)
    monkeypatch.setattr(fonts.fontconfig, "available", lambda _tool: True)
    assert {"Sitka Text", "Sitka Small"} <= await fonts.installed_families(tmp_path)


def test_a_windows_set_keeps_the_names_windows_gives_its_fonts_files():
    """On Linux with a Windows PC's own 145 font files, canvas images are the PC's byte for byte, but a page's
    measureText probe over about 311 families found 53 families where the PC finds 73: the closed set kept only the
    listed names, and Windows also names a font's weights ("Segoe UI Light") and its variable
    fonts' named instances ("Segoe UI Variable Display", "Sitka Banner"). A Windows set now accepts those names of its
    families' files (a face keeps one only where it has it)."""
    from lds.runtime.browser import emulation

    extra = fp.windows_names(["Segoe UI", "Sitka Text", "Yu Gothic", "Arial"])
    assert {"Segoe UI Light", "Segoe UI Semibold", "Sitka Banner", "Sitka Small", "Yu Gothic UI Semibold",
            "Arial Black"} <= set(extra)  # fmt: skip
    assert "Segoe UI" not in extra and not fp.windows_names(["Verdana"]) and not fp.windows_names([])
    assert "Sans Serif Collection" in {f for p in fp.PRESETS if p["id"] == "windows-11" for f in p["families"]}
    conf = emulation.fontconfig_conf(["Segoe UI", *fp.windows_names(["Segoe UI"])], None, cache=Path("/tmp/c"))
    assert "<string>Segoe UI Light</string>" in conf  # accepted and kept by the closed set's scan rules
