"""Install LDS Chromium for Windows (build.cmd's last step): chrome.exe and what it loads, from out\\lds, and
lds-build.json as build.sh writes it on Linux, which LDS verifies before it runs the build (lds.runtime.browser.
discovery): the applied series (SRC\\.lds-patches: the LDS series, then win\\patches), the features their patches
declare, args.gn's, the Blink runtime features stable per platform, and the SHA-256 of chrome.exe and of every .dll
and .exe installed (binaries_sha256: chrome.exe is a loader, the browser is chrome.dll and its siblings).

    python manifest.py SRC DEST    (DEST: %ProgramData%\\LDS\\lds-chromium-<version>, where LDS looks)

The files are those of Chromium's own installer (chrome\\installer\\mini_installer\\chrome.release), in one directory:
chrome.exe loads chrome.dll from its own directory when there is no version directory. DEST gets an ACL of its own
(no inheritance): Administrators, SYSTEM and the installing user may change it, Users only read it, so no other user
plants a DLL that chrome.exe would load."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERIES = (HERE.parent / "patches", HERE / "patches")
# chrome.release's sections of a Chromium (not Google Chrome) build; DXC: dxcompiler.dll, which Dawn's D3D12 backend
# loads for every WebGPU device (dawn_use_built_dxc, on for Windows x64): without it requestDevice() fails
SECTIONS = ("GENERAL", "HIDPI", "FFMPEG", "DXC")
# the series' features (LDS-Features lines) whose code is Linux's and has no Windows counterpart in this build
V4L2 = "v4l2loopback cameras are Linux's; a Windows profile's cameras are the engine's file cameras (0065)"
FONTS = "Linux's font stack (fontconfig, the font service): Windows' text is DirectWrite's until win-0033"
NOT_ON_WINDOWS: dict[str, str] = {
    "camera_facing": V4L2,
    "video_devices": V4L2,
    **{
        f: FONTS
        for f in (
            "font_platform",
            "metric_compat_gate",
            "hidden_substitutes",
            "hidden_substitutes_listed",
            "font_fallback",
            "font_optical_size",
        )
    },
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def release_files(src: Path, out: Path) -> list[Path]:
    """The files of chrome.release's sections that this build made (wildcards expanded), relative to out."""
    text = (src / "chrome" / "installer" / "mini_installer" / "chrome.release").read_text(encoding="utf-8")
    files, section = [], None
    for line in text.splitlines():
        line = line.strip()
        if m := re.fullmatch(r"\[(\w+)\]", line):
            section = m.group(1)
        elif section in SECTIONS and line and not line.startswith("#"):
            pattern = line.split(":", 1)[0].strip()
            files += [p.relative_to(out) for p in sorted(out.glob(pattern.replace("\\", "/"))) if p.is_file()]
    return files


# fontconfig's default rules (its meson build's conf_links with the default options: slight hinting, no subpixel
# rendering, no bitmaps but emoji), the system configuration of the Windows build as /etc/fonts is on Linux
CONF_LINKS = (
    "10-scale-bitmap-fonts.conf", "10-yes-antialias.conf", "11-lcdfilter-default.conf", "20-unhint-small-vera.conf",
    "30-metric-aliases.conf", "40-nonlatin.conf", "45-generic.conf", "45-latin.conf", "48-guessfamily.conf",
    "48-spacing.conf", "49-sansserif.conf", "50-user.conf", "51-local.conf", "60-generic.conf", "60-latin.conf",
    "65-fonts-persian.conf", "65-nonlatin.conf", "69-unifont.conf", "80-delicious.conf", "90-synthetic.conf",
    "10-hinting-slight.conf", "10-sub-pixel-none.conf", "70-no-bitmaps-except-emoji.conf",
)  # fmt: skip


def install_fontconfig(src: Path, out: Path, dest: Path) -> dict | None:
    """win-0033's fontconfig beside chrome.exe: lds_fontconfig.dll (the library a page's fonts are matched with, for
    lds.platform.fontconfig's fc-list, fc-match and fc-query) and fonts\\fonts.conf with conf.d (its default rules,
    Windows' font directory): where fontconfig on Windows looks beside the executable when no FONTCONFIG_FILE names a
    configuration, so a start without LDS has fonts too; None in a build without it."""
    dll = out / "lds_fontconfig.dll"
    if not dll.is_file():
        return None
    shutil.copy2(dll, dest / dll.name)
    fc = src / "third_party" / "fontconfig" / "src"
    conf = dest / "fonts"
    (conf / "conf.d").mkdir(parents=True)
    for name in CONF_LINKS:
        shutil.copy2(fc / "conf.d" / name, conf / "conf.d" / name)
    text = (fc / "fonts.conf.in").read_text(encoding="utf-8")
    for key, value in (("@FC_DEFAULT_FONTS@", "\t<dir>WINDOWSFONTDIR</dir>"), ("@FC_FONTPATH@", ""),
                       ("@CONFIGDIR@", "conf.d"), ("@FC_CACHEDIR@", "LOCAL_APPDATA_FONTCONFIG_CACHE")):  # fmt: skip
        text = text.replace(key, value)
    (conf / "fonts.conf").write_text(text, encoding="utf-8")
    version = re.search(r"version: '([^']+)'", (fc / "meson.build").read_text(encoding="utf-8"))
    return {"dll": dll.name, "conf": "fonts/fonts.conf", "version": version.group(1) if version else ""}


def restrict(dest: Path) -> None:
    """DEST's own ACL: full control for Administrators, SYSTEM and this user, read and execute for Users and, as
    Chrome's installer grants them, for the AppContainer packages Chromium's sandboxed processes run in."""
    user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
    # DEST is still empty: what it gets inherits this ACL
    subprocess.run(["icacls", str(dest), "/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", f"{user}:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX",
                    "*S-1-15-2-1:(OI)(CI)RX", "*S-1-15-2-2:(OI)(CI)RX", "/Q"],
                   check=True, stdout=subprocess.DEVNULL)  # fmt: skip


def clear(dest: Path) -> None:
    """Empty DEST, keeping its ACL. Windows deletes no file a process has mapped (a running session's chrome.dll, an
    LDS server's lds_fontconfig.dll), but lets it be moved: such a file goes to DEST.old beside it, which each install
    empties as far as nothing uses its files any more (rmtree once stopped at one and left half a build)."""
    old = dest.with_name(dest.name + ".old")
    old.mkdir(exist_ok=True)
    for p in old.iterdir():
        with contextlib.suppress(OSError):  # still mapped by a process that started before the last install
            p.unlink()
    for p in sorted(dest.rglob("*"), key=lambda p: len(p.parts), reverse=True):  # a directory after what it holds
        if p.is_dir():
            p.rmdir()
            continue
        try:
            p.unlink()
        except PermissionError:
            p.rename(old / f"{datetime.now(UTC):%Y%m%dT%H%M%S%f}-{p.name}")


def main(src: Path, dest: Path) -> dict:
    out = src / "out" / "lds"
    version = (src / "chrome" / "VERSION").read_text(encoding="ascii")
    v = dict(re.findall(r"^(\w+)=(\d+)$", version, re.M))
    chromium_version = f"{v['MAJOR']}.{v['MINOR']}.{v['BUILD']}.{v['PATCH']}"
    if dest.exists():
        clear(dest)
    dest.mkdir(parents=True, exist_ok=True)
    restrict(dest)  # before any file is in it
    for rel in release_files(src, out):
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out / rel, dest / rel)
    fontconfig = install_fontconfig(src, out, dest)
    # win-0032: the static UCRT's math functions chrome.dll calls without the bionic switch
    shutil.copy2(out / "lds_crt_math.dll", dest / "lds_crt_math.dll")
    # Chrome on Android's ICU data for --lds-icu-data=android (patch 0049), as build.sh installs it
    android_icu = src / "third_party" / "icu" / "android" / "icudtl.dat"
    if android_icu.is_file():
        shutil.copy2(android_icu, dest / "icudtl-android.dat")

    # what the series has that this build lacks: the font features only without win-0033's fontconfig
    missing = {k for k, v in NOT_ON_WINDOWS.items() if fontconfig is None or v != FONTS}
    stamp = (src / ".lds-patches").read_bytes().decode()
    patches, features = [], []
    for line in stamp.splitlines():
        sum_, name = line.split("  ", 1)
        patches.append({"name": name, "sha256": sum_})
        first = (src / ".lds-patches.d" / name).read_bytes().decode().split("\n", 1)[0]
        if first.startswith("LDS-Features:"):
            features += [f for f in first.removeprefix("LDS-Features:").split() if f not in missing]
    args = (HERE.parent / "args.gn").read_text(encoding="utf-8").splitlines()
    if "proprietary_codecs = true" in args:
        features.append("proprietary_codecs")
    if "enable_widevine = true" in args:
        features.append("widevine")
    blink = subprocess.run([sys.executable, str(HERE.parent / "patchtool.py"), "blink-features", str(src)],
                           capture_output=True, text=True, check=True).stdout  # fmt: skip
    binaries = {p.name: sha256(p) for p in sorted(dest.iterdir()) if p.suffix.lower() in {".dll", ".exe"}}
    manifest = {
        "chromium_version": chromium_version,
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "windows",
        "chrome_sha256": binaries["chrome.exe"],
        "binaries_sha256": binaries,
        "patches": patches,
        "features": features,
        "not_on_windows": {k: NOT_ON_WINDOWS[k] for k in sorted(missing)},
        "fontconfig": fontconfig,
        "blink_features": json.loads(blink),
    }
    (dest / "lds-build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    m = main(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"installed {sys.argv[2]} (chrome.dll sha256 {m['binaries_sha256']['chrome.dll']})")
    print(f"LDS finds it in {Path(os.environ.get('PROGRAMDATA') or 'C:/ProgramData') / 'LDS'} or by chromium_path")
