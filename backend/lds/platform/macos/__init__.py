"""macOS specifics of the platform layer."""

from __future__ import annotations

import ctypes
import functools
import os
import plistlib
import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path

_CG = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_CF = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"


@functools.cache
def gui_session() -> bool:
    """Whether this process belongs to a logged-in user's window server session (Aqua); an SSH session's or a daemon's
    does not, and a browser window there is drawn nowhere (Chromium's renderers end at start on a display of scale 0):
    no display, as Linux without DISPLAY."""
    try:
        cg = ctypes.CDLL(_CG)
    except OSError:
        return False
    cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
    session = cg.CGSessionCopyCurrentDictionary()
    if not session:
        return False
    ctypes.CDLL(_CF).CFRelease(ctypes.c_void_p(session))
    return True


class _CGRect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("width", ctypes.c_double), ("height", ctypes.c_double)]


def screen_points() -> tuple[float, float]:
    """The main display's size in points, the unit macOS places windows in (Chromium's DIPs there)."""
    cg = ctypes.CDLL(_CG)
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    cg.CGDisplayBounds.restype, cg.CGDisplayBounds.argtypes = _CGRect, (ctypes.c_uint32,)
    r = cg.CGDisplayBounds(cg.CGMainDisplayID())
    return r.width, r.height


def gui_domain() -> str | None:
    """This user's Aqua login as launchd's domain ("gui/<uid>"), which exists only while the user is logged in at the
    window server (at the console or over Screen Sharing); None without one. Never another user's."""
    domain = f"gui/{os.getuid()}"
    done = subprocess.run(["launchctl", "print", domain], capture_output=True, timeout=10)
    return domain if done.returncode == 0 else None


def start_in_session(domain: str, argv: list[str], cwd: str, workdir: Path) -> Callable[[], None]:
    """Start `argv` in launchd's `domain` (gui/<uid>: the window server session) as a one-shot job; returns its
    unloading, for once the process has started. The job abandons its process group: what it starts in a session of
    its own (the relay's children) runs on. `workdir`: a private directory for the job's plist."""
    label = f"lds.desktop.{secrets.token_hex(6)}"
    plist = workdir / f"{label}.plist"
    job = {"Label": label, "ProgramArguments": argv, "WorkingDirectory": cwd, "RunAtLoad": True,
           "AbandonProcessGroup": True, "ProcessType": "Interactive"}  # fmt: skip
    plist.write_bytes(plistlib.dumps(job))
    try:
        done = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, timeout=30)
    finally:
        plist.unlink(missing_ok=True)
    if done.returncode != 0:
        raise OSError(f"launchctl bootstrap {domain}: {done.stderr.decode(errors='replace').strip()}")

    def unload() -> None:
        subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True, timeout=30)

    return unload


def font_files() -> dict[str, str]:
    """PostScript name -> file of each face CoreText has: the list Chrome's Local Font Access gives a page
    (CTFontCollectionCreateFromAvailableFonts, font_enumeration_data_source_mac.mm), in CoreText's names (a variable
    font's named instance as Skia-Regular_Black, where fontconfig says Skia-Black) and with files outside the font
    directories (PingFang SC's FontServices.framework/Resources/Reserved/PingFangUI.ttc); {} without CoreText."""
    vp, long = ctypes.c_void_p, ctypes.c_long
    try:
        ct = ctypes.CDLL("/System/Library/Frameworks/CoreText.framework/CoreText")
        cf = ctypes.CDLL(_CF)
    except OSError:
        return {}
    for lib, fn, res, args in ((ct, "CTFontCollectionCreateFromAvailableFonts", vp, [vp]),
                               (ct, "CTFontCollectionCreateMatchingFontDescriptors", vp, [vp]),
                               (ct, "CTFontDescriptorCopyAttribute", vp, [vp, vp]), (cf, "CFArrayGetCount", long, [vp]),
                               (cf, "CFArrayGetValueAtIndex", vp, [vp, long]), (cf, "CFRelease", None, [vp]),
                               (cf, "CFStringGetCString", ctypes.c_bool, [vp, ctypes.c_char_p, long, ctypes.c_uint32]),
                               (cf, "CFURLGetFileSystemRepresentation", ctypes.c_bool,
                                [vp, ctypes.c_bool, ctypes.c_char_p, long])):  # fmt: skip
        getattr(lib, fn).restype, getattr(lib, fn).argtypes = res, args
    name_key, url_key = (vp.in_dll(ct, k) for k in ("kCTFontNameAttribute", "kCTFontURLAttribute"))
    out: dict[str, str] = {}
    buf = ctypes.create_string_buffer(4096)
    coll = ct.CTFontCollectionCreateFromAvailableFonts(None)
    descs = ct.CTFontCollectionCreateMatchingFontDescriptors(coll) if coll else None
    try:
        for i in range(cf.CFArrayGetCount(descs) if descs else 0):
            d = cf.CFArrayGetValueAtIndex(descs, i)
            name, url = ct.CTFontDescriptorCopyAttribute(d, name_key), ct.CTFontDescriptorCopyAttribute(d, url_key)
            if name and url and cf.CFStringGetCString(name, buf, len(buf), 0x08000100):  # kCFStringEncodingUTF8
                ps = buf.value.decode()
                if cf.CFURLGetFileSystemRepresentation(url, True, buf, len(buf)):
                    out.setdefault(ps, os.fsdecode(buf.value))
            for ref in (name, url):
                if ref:
                    cf.CFRelease(ref)
    finally:
        for ref in (descs, coll):
            if ref:
                cf.CFRelease(ref)
    return out
