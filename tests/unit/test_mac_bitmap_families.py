"""A Mac host lists its bitmap-only families as CoreText does: fontconfig's 70-no-bitmaps rejected GB18030
Bitmap, so the Cocoa port's closed set (LDS_FONT_FAMILIES) lacked a family every Mac has, and a font-list check
missed it (where it finds it in Safari). Checked with this
host's fontconfig on one of its bitmap fonts under a configuration that rejects bitmaps, as the Mac's does."""

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lds.devicelab import fonts
from lds.platform import fontconfig

PCF = next(iter(sorted(Path("/usr/share/fonts/X11/misc").glob("*.pcf.gz"))), None)
pytestmark = pytest.mark.skipif(not (PCF and shutil.which("fc-list") and shutil.which("fc-query")),
                                reason="fontconfig's tools and an X11 bitmap font")  # fmt: skip


def test_a_mac_lists_its_bitmap_only_families(tmp_path, monkeypatch):
    (tmp_path / "fonts").mkdir()
    shutil.copy(PCF, tmp_path / "fonts")
    query = subprocess.run(["fc-query", "-f", "%{family}\n", str(PCF)], capture_output=True, text=True, check=True)
    family = fonts.parse_families(query.stdout)
    conf = tmp_path / "system.conf"  # the Mac's system configuration: its font folder, bitmaps rejected
    conf.write_text(f"<fontconfig><dir>{tmp_path / 'fonts'}</dir><cachedir>{tmp_path / 'cache'}</cachedir><selectfont>"
                    "<rejectfont><pattern><patelt name='scalable'><bool>false</bool></patelt></pattern></rejectfont>"
                    "</selectfont></fontconfig>")  # fmt: skip
    monkeypatch.setenv("FONTCONFIG_FILE", str(conf))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(fontconfig, "system_conf", lambda: str(conf))
    assert family and not asyncio.run(fonts.installed_families()) & family  # Linux: the configuration as it is
    monkeypatch.setattr(sys, "platform", "darwin")
    assert asyncio.run(fonts.installed_families()) >= family


def test_only_a_mac_identity_takes_the_macs_own_bitmap_family():
    """A Mac host's own families (GB18030 Bitmap among them since the listing above) reach only a Mac identity's set:
    a Windows identity on that host takes the font library alone, whatever this Mac has (a Windows identity's
    fonts.families MISMATCH on a Mac host came from the library's open fonts, the same before and after)."""
    import dataclasses

    from lds.devicelab.resolve import resolve
    from tests.unit.test_device_accuracy import host, profile, rows_of, snap

    mac_host = dataclasses.replace(host(features=("font_platform",)), host_os="macos", chromium_fontconfig=True,
                                   font_families={"Arial", "Helvetica", "Times", "GB18030 Bitmap"},
                                   library_families={"Noto Sans"})  # fmt: skip
    win = resolve(profile(), {"s1": snap("windows_chrome_nvidia", fonts__families=["Arial", "GB18030 Bitmap"])},
                  mac_host)  # fmt: skip
    assert win.env.fonts is None and "none of the families is on the font library" in rows_of(win)["fonts.families"].reason
    lib = resolve(profile(), {"s1": snap("windows_chrome_nvidia", fonts__families=["Arial", "GB18030 Bitmap", "Noto Sans"])},
                  mac_host)  # fmt: skip
    assert lib.env.fonts.library_only and lib.env.fonts.families == ["Noto Sans"]  # the library's file alone
    mac = resolve(profile(), {"s1": snap("macos_safari_m1", fonts__families=["Arial", "Helvetica", "GB18030 Bitmap"])},
                  mac_host)  # fmt: skip
    assert {"Arial", "Helvetica", "GB18030 Bitmap"} <= set(mac.env.fonts.families)
