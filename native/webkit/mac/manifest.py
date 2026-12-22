"""The LDS WebKit for macOS (the Cocoa port) as a prefix LDS runs (lds.runtime.webkit, runner_mac.py): the build's
frameworks, dylibs and XPC services copied into PREFIX/Frameworks (their relative links kept: WebKit.framework's
XPCServices point at the services beside it), and lds-webkit.json, the manifest LDS verifies before a run, as
native/webkit/build.sh and win/manifest.py write it.

    python3 manifest.py SRC [PREFIX]   (SRC: the tree, SRC/WebKitBuild/Release its build
                                        or $WEBKIT_OUTPUTDIR/Release; PREFIX default
                                        ~/Library/Application Support/LDS/lds-webkit-<version>)

"features": the series' features that act on Cocoa and were checked there (those with a Cocoa counterpart in
mac/patches; the other GTK-only parameters have none, the rest is not verified); "not_built": every feature LDS knows,
with the reason it stays out (lds.runtime.webkit takes them out of what the frameworks' markers show)."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERIES = HERE.parent / "patches"
MAC_PATCHES = HERE / "patches"
# what WebKit.framework loads, and its processes: the frameworks, the libraries it links by @loader_path, the services
ITEMS = ("WebKit.framework", "WebCore.framework", "JavaScriptCore.framework", "WebKitLegacy.framework",
         "WebGPU.framework", "WebInspectorUI.framework", "libwebrtc.dylib", "libANGLE-shared.dylib",
         "ANGLEMetalLib.metallib")  # fmt: skip
LIB = "Frameworks/WebCore.framework/Versions/A/WebCore"  # the patches' parameters are mostly WebCore's
# build-webgpu.py's staged tree: the Vulkan loader and SwiftShader of WebGL (mac 0020) and WebGPU (mac 0021), which go
# into Frameworks/ beside libANGLE-shared (the GPU process's sandbox maps them only there), and their licences
WEBGPU_ROOT = Path(os.environ.get("LDS_WEBGPU_ROOT") or Path.home() / "wk-deps" / "webgpu-root")
# the features they bring, verified on Cocoa (native/webkit/README.md, macOS): WebGL on ANGLE's Vulkan and SwiftShader,
# with the device's caps (0018), translated source (0019) and workers (Cocoa's own, on the same SwiftShader) on top
VULKAN_FEATURES = ["webgl_swiftshader", "webgl_caps", "webgl_msl", "webgl_workers", "webgl_gpu_process"]
# and WebGPU on Dawn in the GPU process (0067-0070 with mac 0021: a build with LDS_DAWN=YES, whose WebCore has 0068's
# parameters)
# 0069's webgpu_external_video: on Cocoa GPUQueue's own (Safari's) video and VideoFrame path, checked on Dawn
DAWN_FEATURES = ["webgpu", "webgpu_caps", "webgpu_gpu_process", "webgpu_swiftshader", "webgpu_external_video"]
GTK_ONLY = "a GTK, GLib or GStreamer file only; the Cocoa port needs a counterpart (native/webkit/README.md)"
NO_ROOT = "staged without mac/build-webgpu.py's Vulkan loader and SwiftShader (LDS_WEBGPU_ROOT, mac 0020)"
# every feature lds.runtime.webkit knows (BUILD_SWITCHES, FEATURE_MARKERS, PATCH_FEATURES, MANIFEST_FEATURES) -> why
# the Cocoa build leaves it out; a feature verified on Cocoa moves to FEATURES
# The Cocoa port's mock capture sources are its own (MockRealtimeVideoSourceMac, MockRealtimeAudioSourceMac): 0039,
# 0056, 0059, 0060 and 0062 name the device's cameras, microphones and speakers there (checked on Cocoa), but a camera
# draws WebKit's test pattern or nothing of its file and a microphone beeps (0056/0058/0063/0064's frames, silence and
# rings are GStreamer's): a page would see the mock's own media
MOCK_MEDIA = "built without mac 0029: Cocoa's mock microphone beeps and its processes cannot read the media files"
# without mac 0031 a camera's file or ring gives black frames on Cocoa: the GPU process, where Cocoa captures, has no
# ImageIO to decode their JPEG pictures
CAMERA_FRAMES = "built without mac 0029 and 0031: a camera's file or ring gives black frames (GPU-process capture)"
# 0084-0101's CoreText rules are the Skia ports' text (under USE(SKIA), Skia's files; 0091-0097, 0099, 0101 are not in
# the Mac tree): Cocoa's text is CoreText itself
SKIA_TEXT = "the Skia ports' CoreText emulation (0084-0107, USE(SKIA)): Cocoa draws text with CoreText, as Safari"
NOT_IPHONE = "built without mac 0022 (an iPhone's surface on Cocoa: macOS compiles it for iOS only)"
NOT_BUILT = {
    "ice_ports": "Cocoa uses the native macOS ephemeral range",
    "safari_rtc": "Cocoa uses libwebrtc directly",
    "safari_rtc_codecs": "The codec filter uses GStreamer transceivers",
    "gamepad": "built without mac 0023: Cocoa's Gamepad API would list this Mac's own controllers (GameController)",
    "speech_synthesis": "Cocoa's speechSynthesis lists this Mac's voices (AVSpeechSynthesizer); 0041 is " + GTK_ONLY,
    "encrypted_media": "Cocoa's EME is this Mac's FairPlay (AVFoundation); 0034 is " + GTK_ONLY,
    "webgpu": "built without LDS_DAWN=YES (mac 0021): Cocoa's WebGPU would be WebKit's own on this Mac's Metal GPU",
    "orientation_events": NOT_IPHONE,
    "overflow_scrolling_css": NOT_IPHONE,
    "touch_callout_css": NOT_IPHONE,
    "touch": NOT_IPHONE + ": 0007's pointer and hover are WebPageGLib's, Touch Events iOS's",
    "webgl_workers": NO_ROOT + ": Cocoa's worker WebGL would be this Mac's GPU's",
    "webgl_caps": NO_ROOT + ": WebGL would be ANGLE's Metal on this Mac's GPU",
    "webgl_msl": NO_ROOT,
    "webgl_swiftshader": NO_ROOT + ": WebGL would be ANGLE's Metal on this Mac's GPU",
    "webgl_gpu_process": NO_ROOT + ": WebGL would be ANGLE's Metal on this Mac's GPU",
    "media_types": "0033 is " + GTK_ONLY + "; Cocoa's media types are this Mac's AVFoundation's",
    "media_source_types": "built without mac 0040 (0104's LDS_MEDIA_SOURCE_TYPES on Cocoa): mac 0016 limits "
                          "MediaSource by LDS_MEDIA_TYPES",
    "media_source_containers": "0106 is " + GTK_ONLY + " (AppendPipeline's demuxers); Cocoa's MediaSource parses with "
    "AVFoundation, as Safari",
    "eme_fairplay": "0034 is " + GTK_ONLY,
    "storage_languages": "0035's Accept-Language is libsoup's (the languages come from the override list)",
    "portable_raster": "0038 is Skia's; Cocoa draws with CoreGraphics, as Safari",
    "capture_devices": MOCK_MEDIA,
    "capture_files": CAMERA_FRAMES,
    "default_speaker_label": MOCK_MEDIA,
    "camera_modes": MOCK_MEDIA,
    "camera_controls": MOCK_MEDIA,
    "speech_voices": "0041 is " + GTK_ONLY,
    "webauthn": "built without mac 0028: Cocoa's own WebAuthn answers with this Mac's authenticators (Touch ID)",
    "audio_live": "built without mac 0035: Cocoa's mock microphone plays no live ring (0063's is GStreamer's)",
    "camera_live": CAMERA_FRAMES,
    "audio_sample_rate": "0025 is " + GTK_ONLY + "; Cocoa's AudioContext runs at this Mac's output rate",
    "math_library": "0028's library (CORE-MATH) is not built for macOS: Cocoa's Math is this Mac's libm, Apple's own",
    "media_source_managed": "built without mac 0032: 0029's switch is GTK's SettingsBase.cpp, Cocoa's default its own",
    "web_page_namespace": "built without mac 0030: 0030's WebPageNamespace sources are in GTK's CMake lists only",
    "airplay": "built without mac 0033: Cocoa's AirPlay would be this Mac's routes (AVFoundation) and picker menu",
    "video_presentation_mode": "built without mac 0033: Cocoa's picture-in-picture is this Mac's AVKit and window",
    "apple_pay": "built without mac 0034: Cocoa's ApplePaySession is PassKit's (this Mac's Wallet, off in WKWebView)",
    "webgpu_caps": "built without LDS_DAWN=YES (mac 0021): 0068 is Dawn's",
    "webgpu_swiftshader": "built without LDS_DAWN=YES (mac 0021) or " + NO_ROOT,
    "webgpu_gpu_process": "built without LDS_DAWN=YES (mac 0021): 0070's WebGPU in the GPU process is Dawn's",
    "capture_speakers": MOCK_MEDIA,
    "capture_groups": MOCK_MEDIA,
    "webgpu_external_video": "built without LDS_DAWN=YES (mac 0021): Cocoa's WebGPU would be this Mac's Metal GPU",
    "audio_output_latency": "0076 is " + GTK_ONLY + "; Cocoa's outputLatency is mac 0014's 512 frames, Safari's",
    "webrtc_turn_tls": "0083 is the GStreamer ICE agent's (librice); Cocoa's TURN over TLS is libwebrtc's (mac 0037)",
    "path_coverage_apple": "0086 gives Skia's paths CoreGraphics' coverage; Cocoa draws with CoreGraphics, as Safari",
    **dict.fromkeys(("coretext_text", "coretext_hidden", "coretext_webkit_cascade", "coretext_shared_faces",
                     "coretext_text_order", "coretext_precision", "coretext_metrics", "coretext_gx_arithmetic",
                     "coretext_run_advances", "hvgl_outlines", "coretext_system_font_family",
                     "coretext_fallback_variations", "coretext_pingfang_ui", "coretext_weight_fallback",
                     "coretext_cjk_language", "coretext_system_wght"),
                    SKIA_TEXT),
    "coretext_marks": "the Skia ports' HarfBuzz (native/webkit/harfbuzz) shapes marks as CoreText; Cocoa's is CoreText",
}
# verified on Cocoa (see the docstring): mac 0014 (0025's audio rate), mac 0015 (0041's voices, so speech synthesis
# lists the device's or none, never this Mac's), mac 0016 (0033's media types); 0035's storage quota (the network
# process's NetworkStorageManager, shared code; its Accept-Language half is libsoup's, Cocoa's comes from the
# languages), mac 0017 (0009's relay: WebRTC on libwebrtc, ICE through the session's UDP relay only), mac 0018
# (0036, 0037 and 0045 for an iPhone: iOS's keywords, system colors, font sizes, html.css and control metrics; a
# Mac's are Cocoa's own); shared code checked on Cocoa: device orientation (0008, 0014), text autosizing (Cocoa builds
# it), Chrome for iOS's page-world scripts (0051), getImageData's profile noise (0048), picture-in-picture (0044 with
# mac 0025's refusal); the device's own on Cocoa as on Safari: vDSP's FFT layout (0026's) and Apple's libm and fused
# multiply-adds (0090's: Cocoa's arm64 build links macOS's libm), ARM's default NaN (0027's:
# Apple Silicon stores it), Apple's ICU (libicucore), MediaRecorder's MP4 names and bit rates (0061's: Cocoa's recorder
# is Safari's); shared code checked on Cocoa: 0077's realtime inputs (AnalyserNode, ScriptProcessorNode,
# AudioWorklet) and 0074's v3 translucent rule, its CG exports included, and its noise_webgl_export (CG's drawing
# buffer values, test_webkit_profile_noise.py T3); 0078's keyed pairs (profile_noise_v4) change only LDSNoise.h, the
# header every port shares (not yet run on Cocoa: test_webkit_profile_noise.py after the next build); 0080's
# noise_readback_webgl (LDSNoise.h and WebGLRenderingContextBase.cpp, shared code; checked on Cocoa by
# test_webkit_profile_noise.py's WebGL-reads test); 0081's noise_parallel_rows (LDSNoise.h on WTF's ParallelHelperPool,
# shared code; checked on Cocoa: a 4096² read runs ldsNoiseRectRows on the caller and three "LDSNoise"
# helper threads, with the model's bytes)
FEATURES: list[str] = ["audio_sample_rate", "speech_synthesis", "speech_voices", "media_types", "storage_languages",
                       "webrtc", "apple_css", "render_theme", "form_control_metrics", "device_orientation",
                       "text_autosizing", "crios_globals", "noise_readback", "picture_in_picture", "audio_dsp_apple",
                       "audio_arith_apple",
                       "nan_canonical", "apple_icu", "safari_recorder", "noise_surfaces", "noise_audio_realtime",
                       "profile_noise_v3", "profile_noise_v4", "noise_webgl_export",
                       "noise_readback_webgl", "noise_parallel_rows",
                       "fingerprinting_protections", "fingerprinting_protections_ios"]  # fmt: skip
# 0087's fingerprinting_protections is WebPageProxy's (the UI process: shared code), checked on Cocoa
# against the system WebKit.framework of macOS 27.2 with Safari's own SPI (_networkConnectionIntegrityPolicy); 0103's
# fingerprinting_protections_ios is the same policy and WebPage.cpp's non-iOS screen rule, which macOS compiles too
# (checked on Cocoa: an iPhone identity's canvas and audio noised, screen 390x844, outer = inner)
# ... and those of the mac layer's patches, listed when the build has them (a marker in WebCore or WebKit.framework):
# mac 0022 (an iPhone's surface; lds.runtime.webkit finds "touch" by 0007's markers), mac 0023 (the Gamepad API without
# this Mac's pads), mac 0028 (0042's WebAuthn answers, never this Mac's authenticators), mac 0029 (the device's capture
# devices on WebKit's mock sources: its names and modes, 0058's silent or WAV microphone, the media files readable),
# mac 0030 (0030's window.browser in the Cocoa lists), mac 0031 (a camera's file and live ring decoded by VideoToolbox
# in the GPU process: 0056's and 0064's frames), mac 0032 (0029's MediaSource switch), mac 0033 (0031's AirPlay without
# a receiver and the presentation mode without this Mac's picture-in-picture), mac 0034 (0043's Apple Pay answers on
# Cocoa's own ApplePaySession and PaymentRequest, with Safari 18's applePayCapabilities()), mac 0035 (0063's live
# microphone ring in Cocoa's mock audio unit), mac 0037 (0082's TCP through the relay: TURN over TCP and TLS on
# libwebrtc's TCP sockets, checked on Cocoa by test_webkit_webrtc.py's TURN over TCP and TLS), mac 0040
# (0104's MediaSource list on Cocoa)
MARKED = {b"_ldsTouchEvent:x:y:identifier:": ["touch", "orientation_events", "overflow_scrolling_css",
                                             "touch_callout_css"],
          b"LDS_GAMEPADS": ["gamepad"], b"LDS_WEBAUTHN": ["webauthn"],
          b"LDS_WEB_PAGE_NAMESPACE": ["web_page_namespace"],
          b"LDS_MEDIA_DIR": ["capture_devices", "default_speaker_label", "camera_modes", "capture_speakers",
                             "capture_groups", "camera_controls"],  # 0075's groupId classes in the mock list (checked
          # on Cocoa); 0079's controls on the same mock camera (not yet run on Cocoa: the next build)
          b"VideoToolbox JPEG decoder for the camera": ["capture_files", "camera_live"],
          b"LDS_MEDIA_SOURCE": ["media_source_managed"], b"LDS_MEDIA_SOURCE_TYPES": ["media_source_types"],
          b"LDS_AIRPLAY: no AirPlay receiver": ["airplay", "video_presentation_mode"],
          b"paymentCredentialStatusUnknown": ["apple_pay"],
          b"the microphone plays its live ring": ["audio_live"],
          b"LDS relay refused a TCP connection": ["webrtc_tcp_relay"]}  # fmt: skip


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(src: Path, prefix: Path) -> dict:
    release = Path(os.environ.get("WEBKIT_OUTPUTDIR") or src / "WebKitBuild") / "Release"  # build-webkit's variable
    frameworks = prefix / "Frameworks"
    if frameworks.exists():
        shutil.rmtree(frameworks)
    frameworks.mkdir(parents=True)
    for name in [*ITEMS, *sorted(p.name for p in release.glob("com.apple.WebKit.*.xpc"))]:
        item = release / name
        if item.is_dir():
            shutil.copytree(item, frameworks / name, symlinks=True)
        elif item.exists():
            shutil.copy2(item, frameworks / name)
    features = list(FEATURES)
    binaries = b"".join((frameworks / f"{n}.framework/Versions/A/{n}").read_bytes() for n in ("WebCore", "WebKit"))
    features += [f for marker, names in MARKED.items() if marker in binaries for f in names]
    bundled = []
    webgpu = json.loads((WEBGPU_ROOT / "webgpu.json").read_text()) if (WEBGPU_ROOT / "webgpu.json").is_file() else None
    if webgpu:
        shutil.copy2(WEBGPU_ROOT / "libvulkan.dylib", frameworks / "libvulkan.dylib")
        shutil.copytree(WEBGPU_ROOT / "swiftshader", frameworks / "swiftshader")
        shutil.copytree(WEBGPU_ROOT / "licenses", prefix / "licenses", dirs_exist_ok=True)
        features += VULKAN_FEATURES
        bundled += [f"SwiftShader {webgpu['swiftshader']} (LDS Chromium series and native/webkit/swiftshader patches, "
                    "Reactor on LLVM; Frameworks/swiftshader)",
                    f"Vulkan loader {webgpu['vulkan_loader']} (Khronos, Dawn's DEPS; Frameworks/libvulkan.dylib)",
                    "ANGLE's Vulkan backend (the tree's ANGLE, 0071's lists; linked into libANGLE-shared)"]
        if b"LDS_WEBGPU_FEATURES\0" in (prefix / LIB).read_bytes():
            features += DAWN_FEATURES
            bundled.append(f"Dawn {webgpu['dawn']} (built from source, LDS Chromium 0055 and native/webkit/dawn "
                           "patches; linked into WebCore)")
    commit = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    version = (HERE.parent / "VERSION").read_text().split("WEBKITGTK_VERSION=")[-1].split()[0]
    data = {
        "webkit_version": version,
        "platform": "macos",
        "source": {"tag": f"webkitgtk-{version}", "commit": commit},
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "prefix": str(prefix),
        "lib": LIB,
        "lib_sha256": sha256(prefix / LIB),
        "binaries_sha256": {f"Frameworks/{b}": sha256(frameworks / b) for b in (
            "WebKit.framework/Versions/A/WebKit", "JavaScriptCore.framework/Versions/A/JavaScriptCore")},
        "patches": [{"name": p.name, "sha256": sha256(p)} for p in sorted(SERIES.glob("*.patch"))],
        "mac_patches": [{"name": p.name, "sha256": sha256(p)} for p in sorted(MAC_PATCHES.glob("*.patch"))],
        "features": features,
        "bundled": bundled,
        "not_built": {k: v for k, v in NOT_BUILT.items() if k not in features},
    }
    (prefix / "lds-webkit.json").write_text(json.dumps(data, indent=2) + "\n")
    return data


if __name__ == "__main__":
    tree = Path(sys.argv[1]).expanduser()
    version = (HERE.parent / "VERSION").read_text().split("WEBKITGTK_VERSION=")[-1].split()[0]
    default = Path.home() / "Library" / "Application Support" / "LDS" / f"lds-webkit-{version}"
    out = main(tree, Path(sys.argv[2]).expanduser() if len(sys.argv) > 2 else default)
    print(f"installed {out['prefix']}: {len(out['patches'])} + {len(out['mac_patches'])} patches, "
          f"WebCore sha256 {out['lib_sha256']}")
