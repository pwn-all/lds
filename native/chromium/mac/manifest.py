"""Install LDS Chromium for macOS (build.sh's last step): out/lds/Chromium.app as built, and lds-build.json beside it
(not inside: the bundle stays as its signature seals it), which LDS verifies before it runs the build
(lds.runtime.browser.discovery): the applied series (SRC/.lds-patches: the LDS series, then mac/patches), the features
their patches declare, args.gn's, the Blink runtime features stable per platform, and the SHA-256 of the app's
executable and of every Mach-O file in the bundle (binaries_sha256: Contents/MacOS/Chromium is a launcher, the browser
is the Chromium Framework and its helpers), and with mac-0033 liblds_fontconfig.dylib and fonts/fonts.conf beside the
app (the library a page's fonts are matched with, for lds.platform.fontconfig's fc tools).

    python3 manifest.py SRC DEST    (DEST: ~/Library/Application Support/LDS/lds-chromium-<version>, where LDS looks)

DEST is this user's (0700): no other user can change what the app loads."""

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
MACHO = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")  # 64-bit Mach-O, universal
V4L2 = "v4l2loopback cameras are Linux's; a macOS profile's cameras are the engine's file cameras (0065)"
FONTS = "Linux's font stack (fontconfig, the font service): macOS' text is CoreText's until mac-0033"
LIBM = "bionic's and CORE-MATH's libm are not interposed in an arm64 build yet (mac-0031): this Mac's libm computes"
X86 = "x86 reciprocal estimates: an arm64 Mac runs no x86-64 code paths (mac-0031)"
# the series' features (LDS-Features lines) whose code is Linux's and has no macOS counterpart in this build
NOT_ON_MAC: dict[str, str] = {
    "camera_facing": V4L2,
    "video_devices": V4L2,
    **dict.fromkeys(("font_platform", "metric_compat_gate", "hidden_substitutes", "hidden_substitutes_listed",
                     "font_fallback", "font_optical_size"), FONTS),
    **dict.fromkeys(("libm_bionic", "libm_bionic_math", "libm_cr"), LIBM),
    "raster_vendor": X86,
}  # fmt: skip


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def machos(app: Path) -> dict[str, str]:
    """Every Mach-O file of the bundle (not through symlinks), by its path in the bundle: its SHA-256."""
    out = {}
    for p in sorted(app.rglob("*")):
        if p.is_file() and not p.is_symlink():
            with p.open("rb") as f:
                if f.read(4) in MACHO:
                    out[p.relative_to(app.parent).as_posix()] = sha256(p)
    return out


def install_fontconfig(src: Path, out: Path, dest: Path) -> dict | None:
    """mac-0033's fontconfig beside the app: liblds_fontconfig.dylib (the library a page's fonts are matched with, for
    lds.platform.fontconfig's fc-list, fc-match and fc-query) and fonts/fonts.conf with conf.d (fontconfig's default
    rules, the Windows build's, and this Mac's font directories, PingFang's too: mac-0100 draws its hvgl faces) as the
    system configuration; None without it."""
    lib = out / "liblds_fontconfig.dylib"
    if not lib.is_file():
        return None
    spec = importlib.util.spec_from_file_location("lds_win_manifest", HERE.parent / "win" / "manifest.py")
    win = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(win)  # type: ignore[union-attr]
    shutil.copy2(lib, dest / lib.name)
    fc = src / "third_party" / "fontconfig" / "src"
    conf = dest / "fonts"
    (conf / "conf.d").mkdir(parents=True)
    for name in win.CONF_LINKS:
        shutil.copy2(fc / "conf.d" / name, conf / "conf.d" / name)
    pingfang = "/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved"
    dirs = "".join(f"\t<dir>{d}</dir>\n" for d in ("/System/Library/Fonts", "/Library/Fonts", "~/Library/Fonts",
                                                  pingfang))
    text = (fc / "fonts.conf.in").read_text(encoding="utf-8")
    # conf.d by its full path: fontconfig resolves a relative include against FONTCONFIG_PATH, not this file's
    # directory; the cache beside it, one per install and the only one: a cache keeps a directory's scan while its
    # mtime stays (the system's never changes), so a build whose scanner reads a font otherwise (0100: Apple Color
    # Emoji's colour) starts a new one
    for key, value in (("@FC_DEFAULT_FONTS@", dirs), ("@FC_FONTPATH@", ""), ("@CONFIGDIR@", str(conf / "conf.d")),
                       ("@FC_CACHEDIR@", str(conf / "cache"))):  # fmt: skip
        text = text.replace(key, value)
    others = r'\t<cachedir prefix="xdg">fontconfig</cachedir>\n(\t<!--[^\n]*-->\n)?\t<cachedir>~/.fontconfig</cachedir>'
    text = re.sub(others + r"\n", "", text)
    (conf / "fonts.conf").write_text(text, encoding="utf-8")
    version = re.search(r"version: '([^']+)'", (fc / "meson.build").read_text(encoding="utf-8"))
    return {"dylib": lib.name, "conf": "fonts/fonts.conf", "version": version.group(1) if version else ""}


def main(src: Path, dest: Path) -> dict:
    out = src / "out" / "lds"
    version = (src / "chrome" / "VERSION").read_text(encoding="ascii")
    v = dict(re.findall(r"^(\w+)=(\d+)$", version, re.M))
    chromium_version = f"{v['MAJOR']}.{v['MINOR']}.{v['BUILD']}.{v['PATCH']}"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, mode=0o700)
    dest.chmod(0o700)
    app = dest / "Chromium.app"
    shutil.copytree(out / "Chromium.app", app, symlinks=True)
    # Chrome on Android's ICU data for --lds-icu-data=android (patch 0049), beside the app as build.sh installs it
    android_icu = src / "third_party" / "icu" / "android" / "icudtl.dat"
    if android_icu.is_file():
        shutil.copy2(android_icu, dest / "icudtl-android.dat")
        # mac-0049: each process maps its ICU from the framework's Resources (renderers' sandbox reads the bundle)
        for resources in app.glob("Contents/Frameworks/*.framework/Versions/*/Resources"):
            if (resources / "icudtl.dat").is_file():
                shutil.copy2(android_icu, resources / "icudtl-android.dat")
    fontconfig = install_fontconfig(src, out, dest)
    # what the series has that this build lacks: the font features only without mac-0033's fontconfig
    missing = {k for k, v in NOT_ON_MAC.items() if fontconfig is None or v != FONTS}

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
    binaries = machos(app)
    if fontconfig:
        binaries[fontconfig["dylib"]] = sha256(dest / fontconfig["dylib"])
    manifest = {
        "chromium_version": chromium_version,
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "macos",
        "chrome_sha256": binaries["Chromium.app/Contents/MacOS/Chromium"],
        "binaries_sha256": binaries,
        "patches": patches,
        "features": features,
        "not_on_macos": {k: NOT_ON_MAC[k] for k in sorted(missing)},
        "fontconfig": fontconfig,
        "blink_features": json.loads(blink),
    }
    (dest / "lds-build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    m = main(Path(sys.argv[1]), Path(sys.argv[2]).expanduser())
    print(f"installed {sys.argv[2]} (Chromium sha256 {m['chrome_sha256']}, {len(m['binaries_sha256'])} Mach-O files)")
