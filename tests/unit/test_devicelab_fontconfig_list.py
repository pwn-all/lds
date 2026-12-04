"""A session's report lists the fonts its fontconfig allows where no fc-list is installed (Windows, macOS: the library
answers, lds.platform.fontconfig): every Windows-host session of a Windows identity had fonts.families MISMATCH
(the families' other Windows names, "Calibri Light", read as fonts the set does not allow)."""

import asyncio
from types import SimpleNamespace

from lds.diagnostics import browser


def test_the_fonts_are_listed_without_fc_list(monkeypatch):
    calls = []

    def emulate(argv, env):
        calls.append((argv, env["FONTCONFIG_FILE"]))
        return 0, "Calibri,Calibri Light\nGulim,GulimChe,Dotum,DotumChe\nA\\,B\n"

    monkeypatch.setattr(browser.shutil, "which", lambda tool, path=None: None)
    monkeypatch.setattr(browser.fontconfig, "emulate", emulate)
    ext = browser.DiagnosticsExtension()
    ext.host = SimpleNamespace(spec=SimpleNamespace(env={"FONTCONFIG_FILE": "C:/p/fontconfig/fonts.conf"}))
    got = asyncio.run(ext._fontconfig_families())
    assert calls == [(["fc-list", "--format", "%{family}\\n"], "C:/p/fontconfig/fonts.conf")]
    assert got == [["A,B"], ["Calibri", "Calibri Light"], ["Gulim", "GulimChe", "Dotum", "DotumChe"]]
    ext.host = SimpleNamespace(spec=SimpleNamespace(env={}))  # no profile font set: none
    assert asyncio.run(ext._fontconfig_families()) is None
