"""fontconfig's tools where only its library is installed: Windows has no fc-list, fc-query or fc-match, but the LDS
WebKit prefix bundles libfontconfig (its GStreamer runtime: win/0021's Skia reads fonts through it) and the LDS Chromium
build ships its own as lds_fontconfig.dll (win-0033: the library its pages' fonts are matched with); macOS has neither
tools nor library, and the LDS Chromium build ships liblds_fontconfig.dylib beside its app (mac-0033). LDS calls three
forms, which the library answers with the tools' own formatter (FcPatternFormat), so the output is the same:
`fc-query -f FORMAT FILE...`, `fc-list --format FORMAT` and `fc-match -f FORMAT PATTERN...`, each under the
environment's FONTCONFIG_FILE when given."""

from __future__ import annotations

import ctypes
import functools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOLS = ("fc-query", "fc-list", "fc-match")
# This OS's font directories (a closed fontconfig picks from them, Android's catalog searches them): Windows' fonts and
# the user's, macOS's system, local and user ones and the one CoreText keeps PingFang in (PingFangUI.ttc: a face of the
# set only where the build's fonts.conf lists it, with patch mac-0100, which draws its hvgl outlines through CoreText),
# Linux's system and local ones
SYSTEM_FONT_DIRS: tuple[str, ...] = (
    (str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"),
     str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"))
    if sys.platform == "win32" else ("/System/Library/Fonts", "/Library/Fonts", str(Path.home() / "Library" / "Fonts"),
                                     "/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved")
    if sys.platform == "darwin" else ("/usr/share/fonts", "/usr/local/share/fonts")
)  # fmt: skip


def os_font_files() -> dict[str, str]:
    """The OS font system's faces beyond what fc-query names in SYSTEM_FONT_DIRS, as the face's PostScript name ->
    its file: macOS CoreText's every face, in its own names (lds.platform.macos.font_files); Windows the fonts its
    packages share (file -> file: fc-query names them); {} on Linux, whose font directories hold every file."""
    if sys.platform == "darwin":
        from lds.platform import macos

        return macos.font_files()
    if sys.platform == "win32":
        from lds.platform import windows

        return {p: p for p in windows.shared_font_files()}
    return {}


@functools.cache
def package_font_dirs() -> tuple[str, ...]:
    """The directories of the fonts Windows' packages share (windows.shared_font_files: Windows Terminal's Cascadia
    Code and Mono, inbox on Windows 11), which DirectWrite and so Chrome on Windows list beside SYSTEM_FONT_DIRS;
    () elsewhere. shortcut: read once per process, a package updated since keeps its old directory until a restart."""
    if sys.platform != "win32":
        return ()
    from lds.platform import windows

    return tuple(sorted({str(Path(f).parent) for f in windows.shared_font_files()}))


def query(path: str, fmt: str) -> str:
    """`fc-query -f FMT PATH`'s output: the tool where installed, else the library's (Windows, macOS); "" without
    either."""
    if shutil.which("fc-query"):
        try:
            return subprocess.run(["fc-query", "-f", fmt, path], capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    try:
        return emulate(["fc-query", "-f", fmt, path])[1]
    except OSError:  # a library that does not load
        return ""


def newest_build_file(opt: Path, name: str) -> Path | None:
    """`name` in the newest installed LDS Chromium build, by version: by name 158.0.8127.88 comes after .107, which
    would give profiles the older build's library and conf.d. A copy (.old, -candidate)
    never."""
    builds = [(tuple(map(int, m[1].split("."))), f) for f in opt.glob(f"lds-chromium-*/{name}")
              if (m := re.fullmatch(r"lds-chromium-(\d+(?:\.\d+){3})", f.parent.name))]  # fmt: skip
    return max(builds)[1] if builds else None


@functools.cache
def library_path() -> Path | None:
    """The fontconfig library LDS uses without the tools (Windows, macOS): the newest LDS Chromium build's
    lds_fontconfig.dll (win-0033: every file call in UTF-16) whatever the engine, else the WebKit prefix's GStreamer
    fontconfig-1.dll; macOS: the build's liblds_fontconfig.dylib. None elsewhere or without either. GStreamer's takes
    a path in the ANSI code page (FindFirstFileA, GetFullPathNameA, _open): WebKit's own processes run with UTF-8 as
    theirs (WebKit.manifest, native/webkit/win 0004), LDS's does not, so here it misses every file whose name or
    directory that code page cannot spell (a Cyrillic user's fonts); it answers only on a host without the build.
    shortcut: a WebKit session's generics are predicted with the build's library too, whose scanner (Fontations) also
    names a face GStreamer's FreeType cannot read (hvgl outlines); give WebKit a UTF-16 fontconfig if that matters."""
    from lds.runtime import webkit  # not at the top: the runtime imports lds.devicelab, which imports this
    from lds.runtime.browser import discovery

    if sys.platform == "darwin":  # the newest LDS Chromium build's (mac-0033), whatever the engine
        return newest_build_file(discovery.MAC_OPT, "liblds_fontconfig.dylib")
    if not webkit.WINDOWS:
        return None
    where = webkit.prefix()
    for dll in (newest_build_file(discovery.WIN_OPT, "lds_fontconfig.dll"),
                where / "gstreamer" / "bin" / "fontconfig-1.dll" if where else None):  # fmt: skip
        if dll and dll.is_file():
            return dll
    return None


def system_conf() -> str:
    """The system's fontconfig configuration: /etc/fonts (Linux); on Windows and macOS the copy of fontconfig's own
    (upstream's rules and the OS' font directories) beside library_path()'s library: the Chromium build's, or the
    WebKit prefix's."""
    dll = library_path()
    if dll is None:
        return "/etc/fonts/fonts.conf"
    if dll.name in ("lds_fontconfig.dll", "liblds_fontconfig.dylib"):
        return str(dll.parent / "fonts" / "fonts.conf")  # fontconfig's own default beside chrome.exe or the app
    return str(dll.parent.parent / "etc" / "fonts" / "fonts.conf")


def listing_conf() -> str | None:
    """macOS: the system configuration with bitmap-only faces accepted, to list this Mac's families as CoreText (the
    Cocoa port's text) has them: fontconfig's 70-no-bitmaps rejects GB18030 Bitmap, which every Mac has, Safari draws
    and pages expect of a Mac; None elsewhere (the system configuration as it is)."""
    if sys.platform != "darwin":
        return None
    from xml.sax.saxutils import escape

    accept = '<pattern><patelt name="scalable"><bool>false</bool></patelt></pattern>'
    return (
        f'<?xml version="1.0"?>\n<fontconfig>\n  <include ignore_missing="no">{escape(system_conf())}</include>\n'
        f"  <selectfont><acceptfont>{accept}</acceptfont></selectfont>\n</fontconfig>\n"
    )


def available(tool: str) -> bool:
    """The tool on PATH, or the library that answers for it."""
    return shutil.which(tool) is not None or (tool in TOOLS and library_path() is not None)


class _FontSet(ctypes.Structure):
    _fields_ = [("nfont", ctypes.c_int), ("sfont", ctypes.c_int), ("fonts", ctypes.POINTER(ctypes.c_void_p))]


@functools.cache
def _fc(path: str) -> ctypes.CDLL:
    vp, cp, i = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
    fc = ctypes.CDLL(path)
    for name, res, args in (("FcConfigCreate", vp, []), ("FcInitLoadConfigAndFonts", vp, []),
                            ("FcConfigParseAndLoad", i, [vp, cp, i]), ("FcConfigBuildFonts", i, [vp]),
                            ("FcConfigDestroy", None, [vp]), ("FcPatternCreate", vp, []), ("FcNameParse", vp, [cp]),
                            ("FcPatternDestroy", None, [vp]), ("FcConfigSubstitute", i, [vp, vp, i]),
                            ("FcDefaultSubstitute", None, [vp]), ("FcFontMatch", vp, [vp, vp, ctypes.POINTER(i)]),
                            ("FcFontList", ctypes.POINTER(_FontSet), [vp, vp, vp]),
                            ("FcFontSetCreate", ctypes.POINTER(_FontSet), []),
                            ("FcFontSetDestroy", None, [ctypes.POINTER(_FontSet)]),

                            ("FcPatternFormat", vp, [vp, cp]), ("FcStrFree", None, [vp])):  # fmt: skip
        getattr(fc, name).restype, getattr(fc, name).argtypes = res, args
    # fc-query's scanner: FreeType's (GStreamer's fontconfig) or Fontations' (Chromium's, which has no FreeType)
    query = getattr(fc, "FcFreeTypeQueryAll", None) or fc.FcFontationsQueryAll
    query.restype = ctypes.c_uint
    query.argtypes = [cp, ctypes.c_uint, vp, ctypes.POINTER(i), ctypes.POINTER(_FontSet)]
    fc.lds_query_all = query
    return fc


def _format(fc: ctypes.CDLL, pattern: int, fmt: str) -> str:
    out = fc.FcPatternFormat(pattern, fmt.encode())
    if not out:
        return ""
    try:
        return ctypes.string_at(out).decode("utf-8", "replace")
    finally:
        fc.FcStrFree(out)


def _patterns(fs: ctypes._Pointer) -> list[int]:
    return [fs.contents.fonts[i] for i in range(fs.contents.nfont)] if fs else []


def _config(fc: ctypes.CDLL, conf: str | None) -> int:
    if not conf:
        return fc.FcInitLoadConfigAndFonts()
    config = fc.FcConfigCreate()
    if not (fc.FcConfigParseAndLoad(config, conf.encode(), 1) and fc.FcConfigBuildFonts(config)):
        fc.FcConfigDestroy(config)
        raise OSError(f"fontconfig could not load {conf}")
    return config


def emulate(argv: list[str], env: dict[str, str] | None = None, dll: Path | None = None) -> tuple[int, str]:
    """(exit status, output) of fc-query -f FMT FILE..., fc-list --format FMT or fc-match -f FMT PATTERN..., from the
    library (`dll`, default library_path()): the tools' own formatter, so the same text."""
    dll = dll or library_path()
    if dll is None or len(argv) < 3 or argv[0] not in TOOLS or argv[1] not in ("-f", "--format"):
        return 1, ""
    if dll.suffix == ".dylib" and not os.environ.get("LDS_FC_CHILD"):
        return _in_child(argv, env, dll)
    fc, fmt, rest = _fc(str(dll)), argv[2], argv[3:]
    out: list[str] = []
    if argv[0] == "fc-query":
        for file in rest:
            fs = fc.FcFontSetCreate()
            count = ctypes.c_int()
            fc.lds_query_all(os.fsencode(file), ctypes.c_uint(-1 & 0xFFFFFFFF), None, ctypes.byref(count), fs)
            out += [_format(fc, p, fmt) for p in _patterns(fs)]
            fc.FcFontSetDestroy(fs)
        return (0 if out else 1), "".join(out)
    config = _config(fc, (env or {}).get("FONTCONFIG_FILE") or system_conf())
    try:
        if argv[0] == "fc-list":
            pattern = fc.FcPatternCreate()
            fs = fc.FcFontList(config, pattern, None)
            out = [_format(fc, p, fmt) for p in _patterns(fs)]
            fc.FcFontSetDestroy(fs)
            fc.FcPatternDestroy(pattern)
        else:
            for name in rest:
                pattern = fc.FcNameParse(name.encode())
                fc.FcConfigSubstitute(config, pattern, 0)  # FcMatchPattern
                fc.FcDefaultSubstitute(pattern)
                result = ctypes.c_int()
                if match := fc.FcFontMatch(config, pattern, ctypes.byref(result)):
                    out.append(_format(fc, match, fmt))
                    fc.FcPatternDestroy(match)
                fc.FcPatternDestroy(pattern)
    finally:
        fc.FcConfigDestroy(config)
    return 0, "".join(out)


def _in_child(argv: list[str], env: dict[str, str] | None, dll: Path) -> tuple[int, str]:
    """macOS: the library in a child process. liblds_fontconfig.dylib carries Chromium's allocator, which on load makes
    itself the process's malloc zone: in LDS's own process a later free() of another allocator's memory trapped
    (SIGTRAP), so the library never loads here."""
    import subprocess

    child = {**os.environ, "LDS_FC_CHILD": "1", "LDS_FC_DYLIB": str(dll),
             "PYTHONPATH": str(Path(__file__).resolve().parents[2])}  # fmt: skip
    if env and env.get("FONTCONFIG_FILE"):
        child["FONTCONFIG_FILE"] = env["FONTCONFIG_FILE"]
    else:
        child.pop("FONTCONFIG_FILE", None)
    r = subprocess.run([sys.executable, "-m", "lds.platform.fontconfig", *argv], env=child, capture_output=True,
                       encoding="utf-8", errors="replace", timeout=300, check=False)  # fmt: skip
    return r.returncode, r.stdout


if __name__ == "__main__":  # _in_child's process
    status, text = emulate(sys.argv[1:], dict(os.environ), Path(os.environ["LDS_FC_DYLIB"]))
    sys.stdout.write(text)
    sys.exit(status)
