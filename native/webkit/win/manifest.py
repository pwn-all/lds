"""lds-webkit.json for the LDS WebKit for Windows: the prefix LDS verifies before a run (lds.runtime.webkit.manifest),
as native/webkit/build.sh writes it on Linux. The prefix is the build's Release directory (bin/ holds WebDriver.exe,
MiniBrowser.exe and the WebKit DLLs).

    python manifest.py SRC [PREFIX]    (PREFIX default: SRC\\WebKitBuild\\Release)

"features": the CMake options of build.sh's FEATURES that this build turned on (CMakeCache.txt) and the series'
optional features that work on the Windows port; "not_built": the rest, with the reason (lds.runtime.webkit takes
them out of what a library's markers show)."""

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
SERIES = HERE.parent / "patches"
WIN_PATCHES = HERE / "patches"
# build.sh's FEATURES: manifest feature <- the CMake options that make it
FEATURES = {
    "webrtc": ("ENABLE_WEB_RTC",), "gamepad": ("ENABLE_GAMEPAD",), "speech_synthesis": ("ENABLE_SPEECH_SYNTHESIS",),
    "encrypted_media": ("ENABLE_ENCRYPTED_MEDIA",), "device_orientation": ("ENABLE_DEVICE_ORIENTATION",),
    "orientation_events": ("ENABLE_ORIENTATION_EVENTS",), "text_autosizing": ("ENABLE_TEXT_AUTOSIZING",),
    "overflow_scrolling_css": ("ENABLE_WEBKIT_OVERFLOW_SCROLLING_CSS_PROPERTY",),
    "touch_callout_css": ("ENABLE_WEBKIT_TOUCH_CALLOUT_CSS_PROPERTY",), "webgpu": ("USE_DAWN",),
}
# the series' features (LDS-Features lines, and FEATURE_MARKERS of lds.runtime.webkit) the Windows port cannot use yet
NOT_ON_WINDOWS: dict[str, str] = {}


SWITCH = re.compile(r"^((?:ENABLE|USE)_\w+):BOOL=(ON|OFF)$", re.M)  # a CMake switch in CMakeCache.txt
# what neither build has, with build.sh's reasons (its "not_built"), here for the Windows port
NOT_BUILT = {
    "apple_pay_passkit": "WebKit's ApplePaySession and its WebCore sources build only for Cocoa (SourcesCocoa.txt): "
    "Payment, PaymentMethod, PaymentContact and PaymentMerchantSession wrap PassKit objects, and WebKit's payment "
    "coordinator is Cocoa-only; LDS's answer-only ApplePaySession and PaymentRequest method stand in (patch 0043, "
    "LDS_APPLE_PAY): no payment sheet, no payment",
    "web_authn": "the Windows port has no WebAuthn transport layer: AuthenticatorManager and the local, HID, NFC and "
    "CCID services exist only for Cocoa (UIProcess/WebAuthentication/Cocoa)",
    "libwebrtc": "WebRTC is GStreamer's (webrtcbin) with WebKit's own ICE agent on librice (win/0017); libwebrtc, "
    "Safari's, is not in the release's sources",
    "legacy_encrypted_media": "WebKitMediaKeys (legacy EME) has CDMs only for Cocoa (AVFoundation)",
}
RICE_VERSION = "0.4.3"  # build-rice.ps1's crates
GSTREAMER_ROOT = Path(os.environ.get("LDS_GSTREAMER_ROOT") or r"C:\gstreamer\1.0\msvc_x86_64")  # the build's (0015)
RICE_ROOT = Path(os.environ.get("LDS_RICE_ROOT") or r"C:\wk\deps\rice\root")  # build-rice.ps1's (0017)
FLITE_ROOT = Path(os.environ.get("LDS_FLITE_ROOT") or r"C:\wk\deps\flite\root")  # build-flite.ps1's (0020)
FLITE_VERSION = "2.2"
CORE_MATH_ROOT = Path(os.environ.get("LDS_CORE_MATH_ROOT") or r"C:\wk\deps\core-math")  # build-core-math.ps1's
WEBGPU_ROOT = Path(os.environ.get("LDS_WEBGPU_ROOT") or r"C:\wk\deps\webgpu-root")  # build-webgpu.py's staged tree
# the runtime a GStreamer build needs beside it: the SDK's DLLs, its plugins and the plugin scanner
GSTREAMER_RUNTIME = (("bin", "*.dll"), ("lib/gstreamer-1.0", "*.dll"), ("libexec/gstreamer-1.0", "*.exe"))


def bundle_gstreamer(root: Path, prefix: Path) -> dict:
    """PREFIX\\gstreamer: the GStreamer runtime the build linked (its MSVC SDK at ROOT), so the prefix runs without a
    GStreamer installed and with its own plugin set (lds.runtime.webkit points GStreamer at it)."""
    for sub, pattern in GSTREAMER_RUNTIME:
        (prefix / "gstreamer" / sub).mkdir(parents=True, exist_ok=True)
        for f in (root / sub).glob(pattern):
            shutil.copy2(f, prefix / "gstreamer" / sub / f.name)
    # fontconfig's own configuration (fonts.conf, conf.d: upstream's rules, Windows' font directories), the system
    # configuration of this OS for lds.platform.fontconfig (win/0021), as /etc/fonts is on Linux
    shutil.copytree(root / "etc" / "fonts", prefix / "gstreamer" / "etc" / "fonts", dirs_exist_ok=True)
    pc = (root / "lib" / "pkgconfig" / "gstreamer-1.0.pc").read_text()
    version = re.search(r"^Version: (\S+)", pc, re.M)
    return {"dir": "gstreamer", "version": version.group(1) if version else ""}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(src: Path, prefix: Path) -> dict:
    cache = (prefix / "CMakeCache.txt").read_text(errors="replace") if (prefix / "CMakeCache.txt").exists() else ""
    on = {m.group(1) for m in re.finditer(r"^(\w+):BOOL=ON$", cache, re.M)}
    config = (prefix / "cmakeconfig.h").read_text(errors="replace") if (prefix / "cmakeconfig.h").exists() else ""
    features = sorted(f for f, opts in FEATURES.items() if all(o in on for o in opts))
    series = sorted(SERIES.glob("*.patch"))
    declared = {f for p in series for f in re.findall(r"^LDS-Features: (.+)$", p.read_text(encoding="utf-8"), re.M) for f in f.split()}
    features += sorted(declared - NOT_ON_WINDOWS.keys())
    not_built = {**NOT_BUILT, **NOT_ON_WINDOWS}
    # ports\icu's marker: this build's ICU is Apple's (build.cmd's overlay), as build.sh's apple_icu on Linux
    apple_icu = next(prefix.glob("vcpkg_installed/*/share/icu/apple-icu"), None)
    if apple_icu:
        features.append("apple_icu")
    else:
        not_built["apple_icu"] = "built without ports\\icu (Apple's ICU): WebKitRequirements' ICU"
    # ports\harfbuzz's marker: HarfBuzz 15.2.0 with native/webkit/harfbuzz (build.sh's lib/libharfbuzz.so.0 on Linux)
    harfbuzz = next(prefix.glob("vcpkg_installed/*/share/harfbuzz/lds-harfbuzz"), None)
    if harfbuzz:
        features.append("coretext_marks")
    else:
        not_built["coretext_marks"] = "built without ports\\harfbuzz (native/webkit/harfbuzz): vcpkg's HarfBuzz"
    # 0067-0069: WebGPU on Dawn (win/0004's USE_DAWN), on build-webgpu.py's SwiftShader and Vulkan loader
    webgpu = json.loads((WEBGPU_ROOT / "webgpu.json").read_text()) if "USE_DAWN" in on else None
    if webgpu:
        features.append("webgpu_swiftshader")
    else:  # 0068's adapter parameters need the implementation
        features.remove("webgpu_caps")
        not_built["webgpu_caps"] = "built without USE_DAWN (win/0004, build-webgpu.py): WebGPU has no implementation"
    if "USE_ANGLE_VULKAN" not in on and "webgl_swiftshader" in features:  # 0071 needs ANGLE's Vulkan backend
        features.remove("webgl_swiftshader")
        not_built["webgl_swiftshader"] = "built without USE_ANGLE_VULKAN (win/0004): WebGL stays on Direct3D 11"
    not_built |= {f: "off in this build (CMakeCache.txt)" for f in FEATURES if f not in features}
    commit = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    tag = (HERE.parent / "VERSION").read_text().split("WEBKITGTK_VERSION=")[-1].split()[0] if (
        HERE.parent / "VERSION").exists() else ""  # fmt: skip
    data = {
        "webkit_version": tag,
        "platform": "windows",
        "source": {"tag": f"webkitgtk-{tag}" if tag else "", "commit": commit},
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "prefix": str(prefix),
        "lib": "bin/WebKit2.dll",
        "lib_sha256": sha256(prefix / "bin" / "WebKit2.dll"),
        "javascriptcore_sha256": sha256(prefix / "bin" / "JavaScriptCore.dll"),
        "patches": [{"name": p.name, "sha256": sha256(p)} for p in series],
        "windows_patches": [{"name": p.name, "sha256": sha256(p)} for p in sorted(WIN_PATCHES.glob("*.patch"))]
        + [{"name": f"after/{p.name}", "sha256": sha256(p)} for p in sorted((HERE / "patches-after").glob("*.patch"))],
        "features": features,
        "not_built": not_built,
        # the build's options as build.sh records its CMake arguments: every ENABLE_/USE_ switch of CMakeCache.txt
        "flags": {"cmake": sorted(f"-D{m[1]}={m[2]}" for m in SWITCH.finditer(cache))},
        # win/0021: Skia's fontconfig font manager and FreeType (cmakeconfig.h: an exposed variable, not an option),
        # so lds.runtime.webkit gives sessions GTK's closed font set
        "fontconfig": bool(re.search(r"^#define USE_SKIA_FONTCONFIG 1$", config, re.M)),
    }
    data["bundled"] = []  # build.sh's list: what the prefix carries beside the WebKit DLLs
    if apple_icu:  # icuuc78.dll, icuin78.dll and icudt78.dll in bin\, copied by WebKit's build from vcpkg's
        tag, commit, _, data_sha = apple_icu.read_text().split()
        data["bundled"].append(f"Apple ICU {tag} ({commit[:12]}; data {data_sha[:12]}, build.sh's icudt78l.dat)")
    if harfbuzz:  # harfbuzz.dll in bin\, copied by WebKit's build from vcpkg's
        version, patch_sha = harfbuzz.read_text().split()
        data["bundled"].append(f"HarfBuzz {version} with native/webkit/harfbuzz {patch_sha[:12]} (win/ports/harfbuzz: build.sh's)")
    if next(prefix.glob("vcpkg_installed/vcpkg/info/zlib_1.3.1_*.list"), None):  # ports\zlib, not zlib-ng: PNG bytes
        data["bundled"].append("zlib 1.3.1 (madler's, win/ports/zlib: canvas PNG bytes as the Linux prefix's)")
    if webgpu:  # lib\swiftshader (the adapter), bin\vulkan-1.dll (Dawn opens the loader beside WebKit2.dll), licences
        shutil.copytree(WEBGPU_ROOT, prefix, dirs_exist_ok=True, ignore=shutil.ignore_patterns("webgpu.json"))
        data["bundled"] += [
            f"Dawn {webgpu['dawn']} (built from source, LDS Chromium 0055 and native/webkit/dawn patches; linked into "
            "WebKit2.dll, share/dawn/LICENSE)",
            f"SwiftShader {webgpu['swiftshader']} (LDS Chromium series and native/webkit/swiftshader patches, Subzero; "
            "lib/swiftshader, share/swiftshader/LICENSE)",
            f"Vulkan loader {webgpu['vulkan_loader']} (Khronos, Dawn's DEPS; reads VK_DRIVER_FILES elevated too; "
            "bin/vulkan-1.dll, share/vulkan-loader/LICENSE)"]  # fmt: skip
    if "USE_GSTREAMER" in on:
        data["gstreamer"] = bundle_gstreamer(GSTREAMER_ROOT, prefix)
        data["bundled"].append(f"gstreamer {data['gstreamer']['version']} (its MSVC runtime and plugins)")
    # win/0018: Mozilla's roots (certifi's, as a Linux distribution's store) for curl beside the Windows store, which
    # Windows fills lazily (CryptoAPI fetches a root when a chain first needs it; OpenSSL's import of it never does)
    import certifi  # the build venv's (pip install certifi)

    shutil.copy2(certifi.where(), prefix / "cacert.pem")
    data["ca_bundle"] = {"file": "cacert.pem", "source": f"certifi {certifi.__version__}"}
    if "USE_LIBRICE" in on:  # win/0017's ICE agent: rice-io and rice-proto beside WebKit2.dll
        for dll in (RICE_ROOT / "bin").glob("rice-*.dll"):
            shutil.copy2(dll, prefix / "bin" / dll.name)
        data["bundled"].append(f"librice {RICE_VERSION} (rice-proto, rice-io)")
    # 0028's math library: CORE-MATH's libcr.dll in bin\lds-math, beside JavaScriptCore.dll, as build.sh's lib/lds-math
    commit = re.search(r"^CORE_MATH_COMMIT=(\w+)$", (HERE.parent / "build.sh").read_text(encoding="utf-8"), re.M)[1]
    (prefix / "bin" / "lds-math").mkdir(exist_ok=True)
    for dll in ("libcr.dll", "libapple.dll"):
        shutil.copy2(CORE_MATH_ROOT / dll, prefix / "bin" / "lds-math" / dll)
    shutil.copy2(CORE_MATH_ROOT / "src" / "LICENSE", prefix / "bin" / "lds-math" / "LICENSE.core-math")
    data["bundled"].append(f"CORE-MATH {commit} (bin/lds-math/libcr.dll, libapple.dll)")
    if "USE_FLITE" in on:  # win/0020: speech synthesis's voices, loaded from beside WebKit2.dll at first use
        shutil.copy2(FLITE_ROOT / "bin" / "flite.dll", prefix / "bin" / "flite.dll")
        data["bundled"].append(f"flite {FLITE_VERSION} (US English, CMU lexicon, kal, slt, rms, awb)")
    (prefix / "lds-webkit.json").write_text(json.dumps(data, indent=2) + "\n")
    restrict(prefix)
    return data


def restrict(prefix: Path) -> None:
    """The prefix's own ACL (no inheritance: C:\\'s lets every user change what is created under it): Administrators,
    SYSTEM and this user may change it, Users only read it, so no other user plants a DLL the runner loads; LDS
    refuses a prefix others may write (lds.runtime.webkit.manifest)."""
    user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["icacls", str(prefix), "/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", f"{user}:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX", "/Q"],
                   check=True, stdout=subprocess.DEVNULL)  # fmt: skip
    # what it holds inherits that ACL (/T with the inheritance flags would leave each file an empty DACL)
    subprocess.run(["icacls", str(prefix / "*"), "/reset", "/T", "/Q"], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    source = Path(sys.argv[1])
    out = main(source, Path(sys.argv[2]) if len(sys.argv) > 2 else source / "WebKitBuild" / "Release")
    print(f"wrote lds-webkit.json: {len(out['patches'])} patches, features {', '.join(out['features']) or 'none'}")
