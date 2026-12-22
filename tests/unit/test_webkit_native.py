"""Contract tests over the LDS WebKitGTK sources (native/webkit), without a build: the patch series, the build script's
options and manifest, and the backend's names for both agree; the README lists every patch and every build feature."""

import hashlib
import importlib.util
import math
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from lds.runtime import webkit

REPO = Path(__file__).resolve().parents[2]
NATIVE = REPO / "native/webkit"
_spec = importlib.util.spec_from_file_location("patchtool", REPO / "native/chromium/patchtool.py")
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)

SERIES = pt.series(NATIVE / "patches")
ADDED = {p.name: [ln for _path, (_new, added) in pt.parse(p.text).items() for ln in added] for p in SERIES}
BUILD = (NATIVE / "build.sh").read_text()
README = (NATIVE / "README.md").read_text()


def test_series_is_numbered_and_each_new_patch_is_well_formed():
    """0001-0007 are the deployed series and stay as they are; from 0008 on every hunk's counts match its header. The
    numbers rise from 0001 without repeats; parallel steps of chain W write theirs in their own ranges (0017-0032,
    0033-0040), so a range not used yet leaves a gap."""
    numbers = [int(p.name[:4]) for p in SERIES]
    assert numbers[0] == 1 and numbers == sorted(set(numbers)), numbers
    assert numbers[:16] == list(range(1, 17)), numbers  # the series every later step applies on
    for p in SERIES[7:]:
        assert p.text.startswith("Subject: [PATCH] LDS: "), p.name
        assert not pt.hunk_errors(p.text), (p.name, pt.hunk_errors(p.text))


@pytest.mark.parametrize("platform", ["linux", "mac", "win"])
def test_webkit_series_applies_without_fuzz_or_offset(platform):
    """Use a pristine checkout of the release tag for all ports. Debian's source omits platform files."""
    pristine = os.environ.get("LDS_WEBKIT_PRISTINE")
    if not pristine:
        pytest.skip("set LDS_WEBKIT_PRISTINE to the pristine WebKit release checkout")
    dirs = [NATIVE / "patches"]
    if platform == "mac":
        dirs.append(NATIVE / "mac/patches")
    if platform == "win":
        dirs = [NATIVE / "win/patches", *dirs, NATIVE / "win/patches-after"]
    assert all(any(d.glob("*.patch")) for d in dirs)
    assert pt.check(Path(pristine), dirs) == []


def test_every_marker_the_backend_checks_is_compiled_in_by_a_patch():
    """status() and every runner look for these strings in the library: each is in the code a patch adds."""
    for marker in (*webkit.PATCH_MARKERS, *(m for ms in webkit.FEATURE_MARKERS.values() for m in ms)):
        assert any(marker in ln for lines in ADDED.values() for ln in lines), marker


def test_each_patch_feature_is_declared_by_the_patch_that_reads_its_parameter():
    """PATCH_FEATURES (0025 on): the feature is on exactly one patch's LDS-Features line (build.sh copies those lines
    into lds-webkit.json "features"), and that patch's code reads the parameter: a libwebkit2gtk environment variable
    (the runner looks for its name in the library), or a JSC option (JSC_<name>, read from the environment by
    JavaScriptCore's Options)."""
    declared = {f: [p.name for p in SERIES if f in " ".join(re.findall(r"^LDS-Features: (.*)$", p.text, re.M)).split()]
                for f in webkit.PATCH_FEATURES}  # fmt: skip
    for feature, parameter in webkit.PATCH_FEATURES.items():
        assert len(declared[feature]) == 1, (feature, declared[feature])
        name = parameter.removeprefix("JSC_")
        code = ADDED[declared[feature][0]]
        assert any(f'"{name}"' in ln or f", {name}," in ln for ln in code), (feature, parameter)
    assert "LDS-Features: " in BUILD and ".lds-patches.d/" in BUILD  # the manifest's features include them
    assert webkit.MATH_LIBRARY == "cr" and "lds-math/libcr.so" in BUILD and "CORE_MATH_COMMIT=" in BUILD
    assert webkit.APPLE_MATH == "apple" and '"$CORE_MATH/libapple.so"' in BUILD


def test_every_declared_feature_is_one_the_backend_reads():
    """status() keeps only the manifest features it knows: a patch's LDS-Features name outside PATCH_FEATURES and
    MANIFEST_FEATURES (0045's form_control_metrics: 0037's parameter, no name of its own) would be dropped silently."""
    declared = {f for p in SERIES for ln in re.findall(r"^LDS-Features: (.*)$", p.text, re.M) for f in ln.split()}
    assert declared <= set(webkit.PATCH_FEATURES) | webkit.MANIFEST_FEATURES, declared
    assert "form_control_metrics" in declared


def build_options() -> tuple[list[str], dict[str, list[str]]]:
    """build.sh's LDS_OPTIONS and FEATURES (manifest name -> the configured values it needs), as bash computes them."""
    block = "LDS_OPTIONS=(" + BUILD.split("\nLDS_OPTIONS=(", 1)[1].split("\n\n", 1)[0]
    script = f'set -euo pipefail\n{block}\nprintf "%s\\n" "${{LDS_OPTIONS[@]}}" -- "${{FEATURES[@]}}"'
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
    options, features = out.split("\n--\n")
    return options.split("\n"), {f.split(":")[0]: f.split(":", 1)[1].split() for f in features.splitlines()}


@pytest.mark.skipif(sys.platform == "win32", reason="bash reads build.sh, a bash recipe (Windows: win/build.cmd)")
def test_build_features_switches_and_options_agree():
    """build.sh's manifest names (FEATURES) are the backend's BUILD_SWITCHES; every value they need is an option set
    ON in LDS_OPTIONS (Dawn's USE_DAWN in DAWN_OPTIONS, beside its SDK's path); 2.54's Swift prototypes stay off; the
    switches patch 0008 adds are WebKit preferences it defines (identifier = key minus 'Enabled'), off by default; every
    other switch is a stock WebKit preference."""
    options, names = build_options()
    assert set(names) == set(webkit.BUILD_SWITCHES), names
    on = {o.removeprefix("-D").removesuffix("=ON") for o in options if o.endswith("=ON")}
    on |= set(re.findall(r"-D(\w+)=ON", BUILD.split("\nDAWN_OPTIONS=(", 1)[1].split("\n", 1)[0]))
    assert names["webgpu"] == ["USE_DAWN"] and webkit.BUILD_SWITCHES["webgpu"] == ("WebGPU",)  # the stock switch
    for name, needed in names.items():
        assert set(needed) <= on, (name, needed)
    assert names["webrtc"] == ["ENABLE_WEB_RTC", "USE_GSTREAMER_WEBRTC", "USE_LIBRICE"]
    assert {"-DENABLE_SWIFT_DEMO_URI_SCHEME=OFF", "-DENABLE_BACK_FORWARD_LIST_SWIFT=OFF"} <= set(options)
    prefs = "\n".join(ADDED["0008-lds-build-features.patch"])
    added = set(re.findall(r"^(Lds\w+)Enabled:$", prefs, re.M))
    assert added == {sw for sws in webkit.BUILD_SWITCHES.values() for sw in sws if sw.startswith("Lds")}, added
    assert prefs.count("      default: false") == 3 * len(added)  # WebKitLegacy, WebKit and WebCore: all off


def test_manifest_records_what_status_checks():
    """lds-webkit.json carries the library's path and SHA-256 (status() compares them), the build features, the
    patches, the flags and the features the GTK port cannot build, each with a reason."""
    for key in ('"lib"', '"lib_sha256"', '"features"', '"patches"', '"flags"', '"not_built"', '"source"'):
        assert key in BUILD, key
    for missing in ("apple_pay_passkit", "web_authn", "libwebrtc"):
        assert f'"{missing}": "' in BUILD, missing
    assert "-DCMAKE_INSTALL_RPATH=" in BUILD and "-DCMAKE_INSTALL_LIBEXECDIR=libexec" in BUILD


def test_build_links_apples_icu_as_a_second_icu():
    """SD13: build.sh builds Apple's ICU from a pinned commit and SHA-256 with its own sonames and symbols (library
    suffix, renaming that Apple's uconfig.h turns off switched back on), WebKit's CMake takes it instead of the host's,
    the prefix gets it, and the manifest lists apple_icu (a backend manifest feature) instead of not_built.apple_icu."""
    assert re.search(r"^APPLE_ICU_COMMIT=[0-9a-f]{40}$", BUILD, re.M), "commit"
    assert re.search(r"^APPLE_ICU_SHA256=[0-9a-f]{64}$", BUILD, re.M), "sha256"
    assert "sha256sum -c" in BUILD.split("APPLE_ICU=", 1)[1]  # checked before it is unpacked
    for flag in ("--with-library-suffix=apple", "--with-data-packaging=archive", "--enable-rpath",
                 '"#define U_DISABLE_RENAMING 0"', "-DU_SHOW_CPLUSPLUS_API=1"):  # fmt: skip
        assert flag in BUILD, flag
    for component in ("UC", "I18N", "DATA"):
        assert f"-DICU_{component}_LIBRARY_RELEASE=" in BUILD, component
    assert '"${ICU_OPTIONS[@]}"' in BUILD.split("\nOPTIONS=(", 1)[1].split("\n", 1)[0]
    assert 'apple_icu_install "$ROOT"' in BUILD and "NAMES+=(apple_icu)" in BUILD
    assert "apple_icu" in webkit.MANIFEST_FEATURES and '"apple_icu": "' not in BUILD


def test_the_apple_icu_data_takes_current_zone_rules_and_a_start_checks_its_zone():
    """the four tz files of ICU's own tz update (Chromium 158's release), pinned by commit and
    SHA-256, replace the Apple sources' tz 2024b before the data builds, and a new tz release rebuilds the ICU stage
    (its stamp); a WebKit start refuses a zone the prefix's ICU lacks instead of a page's silent UTC."""
    from lds.core.errors import LdsError

    assert re.search(r"^ICU_TZ_VERSION=20\d\d[a-z]$", BUILD, re.M) and re.search(r"^ICU_TZ_COMMIT=[0-9a-f]{40}$", BUILD, re.M)
    files = re.findall(r'"(zoneinfo64|metaZones|timezoneTypes|windowsZones) ([0-9a-f]{64})"', BUILD)
    assert sorted(f for f, _ in files) == ["metaZones", "timezoneTypes", "windowsZones", "zoneinfo64"], files
    icu = BUILD.split("APPLE_ICU=", 1)[1].split("\nfi\n", 1)[0]
    assert icu.index("sha256sum -c --quiet\n  done") < icu.index("runConfigureICU")  # in place before configure
    assert icu.count("tz $ICU_TZ_VERSION $DEST") == 2  # the stamp: checked and written
    assert webkit.icu_knows_zone(None, "Europe/Berlin") is None and webkit.icu_tz_version(None) is None
    webkit.check_zone(None, "Mars/Base")  # no ICU of its own (the Cocoa port: macOS's zones): nothing to check
    where = webkit.prefix()
    if webkit.icu_tz_version(where) is None:
        pytest.skip("no LDS WebKitGTK prefix with its own ICU on this host")
    assert webkit.icu_knows_zone(where, "Europe/Berlin") and webkit.icu_knows_zone(where, "Mars/Base") is False
    with pytest.raises(LdsError) as e:
        webkit.check_zone(where, "Mars/Base")
    assert e.value.code == "timezone_unknown" and "Mars/Base" in e.value.message


def test_webgl_caps_patch_takes_the_limits_and_formats_the_backend_sends():
    """Patch 0018's ANGLE table lowers exactly the limits a WebKit session's env.webgl_caps may carry (schemas:
    WEBGL_CLAMPABLE_LIMITS and WEBKIT_CLAMPABLE_LIMITS) with the schema's lowest value as its minimum (an ES 2 one for
    Chromium's sizes), and knows every precision format the backend sends (webkit.PRECISIONS)."""
    from lds.schemas.environment import WEBGL_CLAMPABLE_LIMITS, WEBKIT_CLAMPABLE_LIMITS

    code = "\n".join(ADDED["0018-lds-webgl-caps.patch"])
    table = {name: low for name, low in re.findall(r'\{"([A-Z_0-9]+)", ([^,]+),', code)}
    want = {**{k: str(es2) for k, (es2, _es3) in WEBGL_CLAMPABLE_LIMITS.items()},
            **{k: str(low) for k, (low, _high) in WEBKIT_CLAMPABLE_LIMITS.items()}}  # fmt: skip
    want["MAX_ELEMENT_INDEX"] = "(int64_t{1} << 24) - 1"  # (1 << 24) - 1
    want["MIN_PROGRAM_TEXEL_OFFSET"] = "INT64_MIN"  # its bound is the other way: at most -8 (checked in the lambda)
    assert table == want
    assert all(f'{{"{p}", &Caps::' in code for p in webkit.PRECISIONS)


def test_webgl_msl_patch_hands_back_the_stock_source_by_value_and_reads_what_the_backend_sends():
    """0019: rx::ShaderImpl::getDebugInfo returns a std::string by value, so Shader::ldsDebugInfo returns one too (a
    reference to it would dangle on the stock path, which every getTranslatedShaderSource without the parameter takes);
    the one value it compares is the one webkit.webgl_env sends, and nothing else is passed."""
    code = "\n".join(ADDED["0019-lds-webgl-msl.patch"])
    assert "std::string Shader::ldsDebugInfo(" in code and "std::string ldsDebugInfo(" in code
    assert "&Shader::ldsDebugInfo(" not in code and "&ldsDebugInfo(" not in code
    assert re.findall(r'strcmp\(mode, "([^"]+)"\)', code) == ["msl"]
    assert webkit.webgl_env({"translated_source": "msl"}) == {"LDS_WEBGL_TRANSLATED_SOURCE": "msl"}
    assert webkit.webgl_env({"translated_source": "msl-ios"}) == {}


def test_math_library_patch_covers_every_pow_entry_point():
    """0028: Math.pow takes the library's pow both in operationMathPow (the interpreter, Baseline, DFG and its constant
    folding) and in Math::stdPowDouble (FTL's ArithPow, B3's powDoubleInt32 slow path), so no tier keeps glibc's."""
    text = (NATIVE / "patches/0028-lds-math-library.patch").read_text()
    for fn in ("ALWAYS_INLINE double mathPowInternal(double x, double y)",
               "JSC_DEFINE_NOEXCEPT_JIT_OPERATION(stdPowDouble, double, (double x, double y))"):  # fmt: skip
        body = text.split(fn, 1)[1].split("\n }\n", 1)[0]
        assert "\n+    if (auto* function = ldsMathLibrary().pow) [[unlikely]]" in body, fn


def test_voices_and_webauthn_patches_read_the_keys_the_backend_sends():
    """0041 and 0042 take base64 JSON documents (LDS Chromium 0047's and 0048's encoding): the keys their parsers read
    are the ones lds.runtime.webkit.device_env sends, and nothing else is accepted (the parsers count the keys)."""
    import base64
    import json

    from lds.devicelab import engines

    def read(patch):
        return set(re.findall(r'get(?:String|Boolean|Value)\("(\w+)"_s\)', "\n".join(ADDED[patch])))

    assert read("0041-lds-speech-voices.patch") == {"name", "lang", "local", "default", "uri"}
    assert read("0042-lds-webauthn.patch") == {"uvpaa", "conditional", "hybrid", "capabilities"}
    voice = {"name": "Samantha", "lang": "en-US", "local": True, "default": True, "uri": None}
    answers = {"uvpaa": True, "conditional": True, "hybrid": True, "capabilities": engines.SAFARI_CAPABILITIES}
    env = webkit.device_env({"speech_voices": [voice], "webauthn": answers})
    assert json.loads(base64.b64decode(env["LDS_SPEECH_VOICES"])) == [{k: v for k, v in voice.items() if k != "uri"}]
    assert set(json.loads(base64.b64decode(env["LDS_WEBAUTHN"]))) == read("0042-lds-webauthn.patch")
    # Safari's answer when the person cancels its sheet, for create() and get()
    code = "\n".join(ADDED["0042-lds-webauthn.patch"])
    assert 'ldsCancelled = "This request has been cancelled by the user."_s;' in code
    assert code.count("NotAllowedError, ldsCancelled }") == 2


@pytest.mark.skipif("## Patches" not in README, reason="a public export's README is the build guide only")
def test_readme_lists_every_patch_and_build_feature():
    for p in SERIES:
        assert f"`{p.name}`" in README, p.name
    for name, switches in webkit.BUILD_SWITCHES.items():
        assert f"`{name}`" in README and all(f"`{sw}`" in README for sw in switches), (name, switches)


def test_a_touch_devices_mouse_is_its_finger_and_its_wheel_a_flick():
    """Live on a touch device (LDS_MAX_TOUCH_POINTS above 0): the left button's press, drag and release are one
    finger's touch, a hover or the right button nothing, a wheel's delta a flick against it; elsewhere unchanged."""

    def live(points: str) -> webkit.Live:
        return webkit.Live(webkit._Launch([], {}, {"LDS_MAX_TOUCH_POINTS": points}, {}), None)

    phone = live("5")
    hover = {"type": "mouse", "event": "mouseMoved", "x": 1, "y": 2}
    assert phone.finger_input(hover) == [] and phone.finger_input({**hover, "event": "mouseReleased"}) == []
    press = phone.finger_input({"type": "mouse", "event": "mousePressed", "x": 1, "y": 2, "button": "left"})
    drag = phone.finger_input({**hover, "x": 5})
    lift = phone.finger_input({**hover, "event": "mouseReleased", "x": 5})
    assert [m for ms in (press, drag, lift) for m, _ in ms] == [
        {"type": "touch", "event": e, "id": 0, "x": x, "y": 2} for e, x in (("touchStart", 1), ("touchMove", 5),
                                                                              ("touchEnd", 5))]  # fmt: skip
    assert phone.finger_input({"type": "mouse", "event": "mousePressed", "button": "right"}) == []
    flick = phone.finger_input({"type": "wheel", "x": 100, "y": 400, "deltaX": 0, "deltaY": 200})
    events = [m["event"] for m, _ in flick]
    assert events == ["touchStart", *["touchMove"] * webkit.FLICK_STEPS, "touchEnd"], events
    assert (flick[0][0]["y"], flick[-2][0]["y"], flick[-1][0]["y"]) == (400, 200, 200)  # up: the page scrolls down
    assert sum(p for _, p in flick) == pytest.approx(webkit.FLICK_S) and flick[-2][1] == flick[-1][1] == 0
    key = {"type": "key", "event": "keyDown", "key": "a"}
    assert phone.finger_input(key) == [(key, 0.0)]
    assert not live("0")._touch and not live("")._touch and live("10")._touch and not live("11")._touch



def test_a_mac_sessions_capture_files_are_linked_where_its_processes_may_read(tmp_path):
    """mac/0029: LDS_CAPTURE_LIST's files and rings in the run's media directory (LDS_MEDIA_DIR), the same files."""
    import base64
    import json

    photo, wav = tmp_path / "a.mjpeg", tmp_path / "b.wav"
    photo.write_bytes(b"\xff\xd8x")
    wav.write_bytes(b"RIFF")
    listed = [{"kind": "camera", "label": "Front", "facing": "user", "file": str(photo)},
              {"kind": "microphone", "label": "Mic", "facing": "", "file": str(wav)}, {"kind": "speaker", "label": "S"}]
    env = {"LDS_CAPTURE_LIST": base64.b64encode(json.dumps(listed).encode()).decode()}
    webkit.mac_media_dir(env, tmp_path / "media")
    got = json.loads(base64.b64decode(env["LDS_CAPTURE_LIST"]))
    assert env["LDS_MEDIA_DIR"] == str((tmp_path / "media").resolve()) and got[2] == listed[2]
    assert [Path(x["file"]).parent for x in got[:2]] == [tmp_path / "media"] * 2
    assert Path(got[0]["file"]).stat().st_ino == photo.stat().st_ino  # linked: a ring stays live
    empty: dict = {}
    webkit.mac_media_dir(empty, tmp_path / "none")
    assert empty == {} and not (tmp_path / "none").exists()


def test_a_safari_identity_draws_coretexts_hidden_faces_safaris_synthetic_bold_and_apple_kern_variations():
    """0085 (feature coretext_hidden): after the system font CoreText's own cascade and after a list
    without the character its last fallback (the tables LDS Chromium 0122 has), a hidden face by its file, a content
    language's CJK faces first; no page finds a dot-prefixed family (Safari's isDotPrefixedForbiddenFont); Safari's
    synthetic bold (size / 36 per glyph, drawn twice, outline not emboldened: Skia at 700, 175.631 at 16 px); an Apple
    'kern' table's variation subtables at the instance, toward zero (Skia at wdth 1.3: -52, not -53)."""
    code = "\n".join(ADDED["0085-lds-coretext-hidden.patch"])
    assert "family.startsWith('.')" in code and "ldsAppleCSS() != LDSApplePlatform::None" in code
    assert "LDSCoreText::tableFace(true, character)" in code and "LDSCoreText::tableFace(false, character)" in code
    assert "makeFromFile(chosen->file.c_str(), chosen->index & 0xFFFF)" in code and "systemCJKFirst" in code
    assert "return size / 36;" in code and "m_syntheticBoldOffset = LDSCoreText::syntheticBoldOffset" in code
    assert "isSyntheticBold && !LDSCoreText::enabled()" in code and "position.x() + offset" in code
    assert "std::trunc(base + variation)" in code and "coverage & 0x2000" in code
    assert "LDS-Features: coretext_hidden" in (NATIVE / "patches/0085-lds-coretext-hidden.patch").read_text()


def test_a_safari_identity_runs_safaris_own_fingerprinting_protection_and_system_ui_cascade():
    """0087 adds AdvancedPrivacyProtections::FingerprintingProtections to every main-frame navigation's
    policies with LDS_FINGERPRINTING_PROTECTIONS=1 (Safari 26+'s default for all browsing; WebKit's own screen rule and
    noise then run); 0088 draws text after system-ui as Safari's WebKit walks the system font's cascade list (Menlo for
    U+270C, .Hiragino Kaku Gothic Interface through .AppleJapaneseFont for kana and U+261D, on the system font's line)."""
    code = "\n".join(ADDED["0087-lds-fingerprinting-protections.patch"])
    assert 'getenv("LDS_FINGERPRINTING_PROTECTIONS")' in code and "AdvancedPrivacyProtections::FingerprintingProtections" in code
    assert "adjustAdvancedPrivacyProtectionsIfNeeded" in (NATIVE / "patches/0087-lds-fingerprinting-protections.patch").read_text()
    assert webkit.PATCH_FEATURES["fingerprinting_protections"] == "LDS_FINGERPRINTING_PROTECTIONS"
    cascade = (NATIVE / "patches/0088-lds-coretext-webkit-cascade.patch").read_text()
    header = "\n".join(ln[1:] for ln in cascade.split("LDSCoreTextFallback.h", 2)[2].splitlines() if ln[:1] in " +")
    faces = re.findall(r'^    \{"([^"]*)", "([^"]*)"\},$', header, re.M)
    table = header.split("kCoreTextSystemRanges[] = {", 1)[1].split("};", 1)[0]
    ranges = [(int(a, 16), int(b, 16), int(i)) for a, b, i in re.findall(r"\{0x([0-9A-F]+), 0x([0-9A-F]+), (\d+)\}", table)]
    face = lambda c: next(faces[i][0] for a, b, i in ranges if a <= c <= b)  # noqa: E731
    assert face(0x270C) == face(0x2764) == "Menlo"
    assert face(0x3042) == face(0x261D) == face(0x2702) == ".Hiragino Kaku Gothic Interface"
    assert 'family == ".Hiragino Kaku Gothic Interface"' in cascade and "fixed4096(1980, size, 2048)" in cascade


def test_a_hidden_face_after_the_system_font_is_one_font_run_on_coretexts_line():
    """0089: the fallback made a hidden face anew for each character, so each was a Font and a font run of
    its own and HarfBuzz shaped every letter alone (سلام after system-ui 39.34 px at 16 px, Safari 27.2 joins it in
    29.12); one typeface per face file and variation position makes the text one run. .SF Arabic gets CoreText's line
    gap there, 0 (a line of 20 at 16 px, not 21)."""
    patch = (NATIVE / "patches/0089-lds-coretext-shared-faces.patch").read_text()
    code = "\n".join(ADDED["0089-lds-coretext-shared-faces.patch"])
    assert "thread_local std::map<std::string, sk_sp<SkTypeface>> faces;" in code
    # the helper and the three faces the fallback makes itself: hidden, chosen by weight trait, .AppleColorEmojiUI
    assert code.count("ldsSharedFace(") == 4 and "makeFromStream(std::move(stream), 1)" in code
    assert 'if (family == ".SF Arabic")\n        lineGap = 0;' in code
    assert "LDS-Features: coretext_shared_faces" in patch and "coretext_shared_faces" in webkit.MANIFEST_FEATURES


def test_a_safari_identitys_simple_text_is_summed_in_the_texts_order():
    """0091: Safari measures simple text (Hebrew letters without points too: FontCascade::codePath) with
    WidthIterator, which adds the advances in the text's order; HarfBuzz gives a right-to-left run's glyphs in visual
    order (שלום after Apple Chancery at 16 px: Safari 36.45960998535156, the visual sum 36.45961380004883). Only text
    Safari takes as simple and that has a right-to-left run is summed again; complex text (Arabic) keeps the visual
    order, CoreText's line in Safari. Safari's code path is Cocoa's, from the characters (the Windows port's own
    codePath takes every kerned text of two characters or more as complex)."""
    patch = (NATIVE / "patches/0091-lds-coretext-text-order.patch").read_text()
    code = "\n".join(ADDED["0091-lds-coretext-text-order.patch"])
    assert list(pt.parse(patch)) == ["Source/WebCore/platform/graphics/ComplexTextController.cpp"]
    assert "if (ldsTextOrder && !m_isLTROnly) {" in code and "m_totalAdvance.setWidth(width);" in code
    # Safari's code path from the characters, as Cocoa's codePath: the Windows port's takes kerned text as complex
    assert ": FontCascade::characterRangeCodePath(m_run->span16());" in code
    assert "ldsSafariPath != FontCascade::CodePath::Complex;" in code and "m_fontCascade->codePath(" not in code
    assert "ldsStringOffsets.append(complexTextRun->stringLocation() + characterIndex);" in code
    assert "LDS-Features: coretext_text_order" in patch and "coretext_text_order" in webkit.MANIFEST_FEATURES

    # the rule on Safari's floats: the logical sum is Safari's, the visual one is what the session gave
    def total(widths):
        out = 0.0
        for w in widths:
            out = struct.unpack("f", struct.pack("f", out + w))[0]
        return out

    letters = [12.632536888122559, 8.427759170532227, 4.496018409729004, 10.903299331665039]  # ש ל ו ם, Safari's
    assert total(letters) == 36.45960998535156 and total(letters[::-1]) == 36.45961380004883


def test_a_safari_identity_kerns_advances_and_boxes_glyphs_in_coretexts_arithmetic():
    """0092, CoreText on macOS 27.2: CTFontShapeGlyphs (Safari's WidthIterator) adds the
    kerning in double to Font::widthForGlyph's float, a CTRun (complex text) to the exact advance, which CoreText
    scales by size / upem; both put a pair's kerning on its first glyph, where HarfBuzz's kern/kerx machine splits it;
    a variable face's kerning is in 16.16 font units; a gvar face without HVAR keeps its advance as a 16.16 fraction of
    the em, truncated; a glyph box is the outline's, rounded out to whole units (Skia's path is from 64 px, 1/4096 em);
    a weight-trait tie in fallback goes to the lighter face, not to fontconfig's listing order."""
    name = "0092-lds-coretext-precision.patch"
    patch = (NATIVE / "patches" / name).read_text()
    skia = "Source/WebCore/platform/graphics/skia/"
    assert set(pt.parse(patch)) == {skia + f for f in ("ComplexTextControllerSkia.cpp", "FontSkia.cpp", "LDSCoreText.h",
                                                         "SkiaHarfBuzzFont.cpp")}
    code = "\n".join(ADDED[name])
    assert "(widthIterator ? static_cast<double>(exact) : exactAdvance(font, glyph).value_or(exact)) + kerning" in code
    assert "return (*units + track) * (size / *upem);" in code  # CoreText's scale
    assert "positions[i - 1].x_advance += position.x_offset;" in code and "!hb_ot_layout_has_positioning(hbFace)" in code
    assert "withKerning.append({ HB_TAG('k', 'e', 'r', 'n'), kerning, 0, static_cast<unsigned>(-1) });" in code
    assert "lds.kernUnits.append(added[i] == tracking ?" in code  # only where unkerned shaping added the tracking
    assert "hb_font_set_var_coords_normalized(fineFont.get(), coordinates.span().data(), coordinates.size());" in code
    assert "return std::floor(units * 65536 / *upem) / 65536 * size + track * size / *upem;" in code
    assert "hb_font_draw_glyph(unscaled, glyph, pathDrawing(), &outline);" in code
    # a weight-trait tie: the lighter face, a named one before a variable font's unnamed pattern, then name and file
    assert "std::tie(faceWeight, unnamed, postScript, path)" in code
    assert "< std::tie(best->weight, bestUnnamed, best->postScriptName, best->file)" in code
    assert "LDS-Features: coretext_precision" in patch and "coretext_precision" in webkit.MANIFEST_FEATURES

    def f32(x):
        return struct.unpack("f", struct.pack("f", x))[0]

    def total(widths):
        out = 0.0
        for w in widths:
            out = f32(out + w)
        return out

    # Marker Felt's 'Hamburgefonstiv' at 13 px (1000 units, 13 kerned pairs): the float advance plus the kerning
    # (CTFontShapeGlyphs, Safari's simple text) against the exact one plus it (a CTRun's, complex text)
    units = [500, 460, 720, 430, 410, 380, 420, 380, 360, 410, 490, 370, 360, 200, 440]
    kerning = [38, 0, 46, 44, 46, 21, 30, 59, 51, 43, 40, 64, 69, 87, 0]
    scale = 13 / 1000  # CoreText's: 637 units are 637 * (13 / 1000) = 8.2809999999999988 px, not 637 * 13 / 1000
    assert total([f32(f32(u * scale) + k * scale) for u, k in zip(units, kerning, strict=True)]) == 90.58399963378906
    assert total([f32(u * scale + k * scale) for u, k in zip(units, kerning, strict=True)]) == 90.5840072631836
    assert 637 * scale == 8.2809999999999988 and 637 * 13 / 1000 == 8.2810000000000006
    # American Typewriter's '0123' at 13 px, '01' kerned -92 and '12' -42: on the first glyph (CoreText) against
    # HarfBuzz's split (-46, -46 - 21, -21)
    assert total([f32(f32(637 * scale) + k * scale) for k in (-92, -42, 0, 0)]) == 31.381999969482422
    assert total([f32(637 * 13 / 1000 + k * 13 / 1000) for k in (-46, -67, -21, 0)]) == 31.382001876831055
    # Optima's 'Hamburgefonstiv' at 13 px, 'iv' kerned -18: on 'i' (CoreText) against split -9 and -9 (HarfBuzz)
    units = [778, 500, 833, 556, 556, 333, 500, 500, 278, 556, 556, 389, 278, 278, 500]
    assert total([f32(f32(u * (13 / 1000)) + (-18 * (13 / 1000) if i == 13 else 0)) for i, u in enumerate(units)]) \
        == 95.84899139404297
    assert total([f32(u * 13 / 1000 + (-9 * 13 / 1000 if i in (13, 14) else 0)) for i, u in enumerate(units)]) \
        == 95.8489990234375
    # .ThonburiUI (2560 units, no HVAR): ไทย at 10 px in 16.16 of the em, truncated, against hmtx
    em = [math.floor(u * 65536 / 2560) / 65536 * 10 for u in (1190, 1648, 1537)]
    assert total([f32(a) for a in em]) == 17.089691162109375
    assert total([f32(u * 10 / 2560) for u in (1190, 1648, 1537)]) == 17.08984375
    # Hiragino Sans W8's あ top, 833 of 1000 units, at 16 px as a LayoutUnit (truncated to 1/64): exact, Skia's 64 px path
    assert int(f32(833 * 16 / 1000) * 64) / 64 == 13.3125
    assert int(f32(round(833 * 64 / 1000 * 64) / 64 * 1000 / 64 * 16 / 1000) * 64) / 64 == 13.328125


def test_a_safari_identitys_line_metrics_and_simple_texts_boxes_are_coretexts_and_width_iterators():
    """0093, CoreText on macOS 27.2 and Safari 27.2's engine: a face's ascent,
    descent and line gap are a TrueType face's units as a 16.16 fraction of the em, a CFF face's units times its scale
    1 / upem rounded up in 1/2^27, both times size / upem (0084's 1/4096 px is the same only at 16 px); simple text's
    boxes are each character's cmap glyph's, before shaping, its width WidthIterator's sum; a glyph box is all the
    outline's points' as a FloatRect of CoreText's CGRect; a synthetic oblique is measured upright; a GX font's weight
    in double, its bold bit from trait 0.2389, its kern variation subtables each truncated."""
    name = "0093-lds-coretext-metrics.patch"
    patch = (NATIVE / "patches" / name).read_text()
    graphics = "Source/WebCore/platform/graphics/"
    assert set(pt.parse(patch)) == {graphics + f for f in (
        "ComplexTextController.cpp", "ComplexTextController.h", "FontCascade.cpp", "skia/FontCacheSkia.cpp",
        "skia/FontSkia.cpp", "skia/LDSCoreText.h")}  # fmt: skip
    code = "\n".join(ADDED[name])
    assert "std::round(units * 65536 / upem) / 65536 : units * std::ceil(134217728.0 / upem) / 134217728;" in code
    assert "return em * upem * (size / upem);" in code and "double ascent = metric(*a)" in code
    assert "Glyph glyph = font->glyphForCharacter(character);" in code  # the cmap glyph, not the shaped one
    assert "right = std::max<float>(0, bounds.maxX() - advance);" in code and "glyphOverflow->right = *right;" in code
    assert "outline.computeBounds()" in code and "path->getBounds()" in code  # off-curve points too
    assert "return std::array<float, 4> { x, -(y + height), width + boldOffset, height };" in code
    assert "static_cast<float>((weight + 109.3) / 523.7)" in code and "variedGX(face) ? 0.2388" in code
    assert "variation += std::trunc(last->scalars[*subtable.tuple] * value);" in code
    assert "font.getSkewX()" not in code and "linear.setSkewX(0);" in code and "em.setSkewX(0);" in code
    assert "LDS-Features: coretext_metrics" in patch and "coretext_metrics" in webkit.MANIFEST_FEATURES

    def f32(x):
        return struct.unpack("f", struct.pack("f", x))[0]

    def coretext(units, size, upem, truetype):
        em = round(units * 65536 / upem) / 65536 if truetype else units * math.ceil(2**27 / upem) / 2**27
        return em * upem * (size / upem)

    # Optima's line box at 32 px (919 and 268 of 1000 units): CoreText's 37.984375, 0084's 1/4096 px 37.98388671875
    assert coretext(919, 32, 1000, True) + coretext(268, 32, 1000, True) == 37.984375
    assert round(919 * 32 / 1000 * 4096) / 4096 + round(268 * 32 / 1000 * 4096) / 4096 == 37.98388671875
    # Hiragino Sans (CFF, 1000 units): 880 at 16 px, and its line box with the 3 px descent of FontCoreText.cpp
    assert coretext(880, 16, 1000, False) == 14.080028533935547
    assert f32(coretext(880, 16, 1000, False)) + 3 == 17.080028533935547
    # Skia at 700 and 48 px, 'Ha' (1619 and 1096 of 2048 units, synthetic bold 48 / 36 each): WidthIterator's sum
    # (unshaped advances, the range's shaping difference, then the bold) against the emboldened advances' sum
    s, bold = 48 / 2048, f32(48 / 36)
    h, a = f32(1619 * s), f32(1096 * s)
    width = f32(h + a)
    assert f32(f32(f32(width + f32(width - width)) + bold) + bold) == 66.29948425292969
    assert f32(f32(h + bold) + f32(a + bold)) == 66.29947662353516
    # Zapfino's 'g' at 48 px (x -1380..725 of 1000 units, advance 28.8): CoreText's CGRect to float, 6 px of right
    # overflow as a LayoutUnit; a rectangle of its float edges 5.984375
    x, w = f32(-1380 * 0.048), f32(725 * 0.048 - -1380 * 0.048)
    assert int(f32(f32(x + w) - f32(28.8)) * 64) / 64 == 6
    edge = f32(-1380 * 0.048)
    assert int(f32(f32(edge + f32(f32(725 * 0.048) - edge)) - f32(28.8)) * 64) / 64 == 5.984375
    # CSS 900 as Skia's wght: denormalizeGXWeight's double literals, not float arithmetic
    assert f32((900 + 109.3) / 523.7) == 1.927248477935791 and f32(f32(900 + f32(109.3)) / f32(523.7)) == 1.9272483587265015
    # Skia's 'r' + 'g' at font-stretch 75% (wdth 0.75): -35 plus the condensed subtable's 2 at 0.658, truncated
    scalar = (1 - 0.75) / (1 - 0.6199798583984375)
    assert -35 + math.trunc(2 * scalar) == -34 and math.trunc(-35 + 2 * scalar) == -33


def test_a_safari_identity_takes_coretexts_gx_instances_kern_variations_and_cross_stream_boxes():
    """0094, CoreText on macOS 27.2 and Safari 27.2's engine: a variable font's
    normalized coordinate (within 1e-4 of the default the default; the value in 16.16 toward zero; the quotient toward
    zero; F2DOT14 rounded half up), a GX instance's advance from gvar's advance point (float products and sum; a simple
    glyph's sum rounded half away from zero, a composite's position half up), Apple kern variations at those
    coordinates, Safari's boxes moved by CoreText's cross-stream pen, right-to-left kerning on the left glyph and runs
    summed in the text's order, a composite cascade entry's hidden face at its named instance."""
    name = "0094-lds-coretext-gx-arithmetic.patch"
    patch = (NATIVE / "patches" / name).read_text()
    graphics = "Source/WebCore/platform/graphics/"
    assert set(pt.parse(patch)) == {graphics + f for f in (
        "ComplexTextController.cpp", "ComplexTextController.h", "skia/ComplexTextControllerSkia.cpp",
        "skia/FontCacheSkia.cpp", "skia/LDSCoreText.h", "skia/LDSCoreTextFallback.h", "skia/SkiaHarfBuzzFont.cpp")}  # fmt: skip
    code = "\n".join(ADDED[name])
    assert "if (std::abs(v - byDefault / 65536.0) >= 1e-4)" in code and "static_cast<int64_t>(v * 65536), minimum, maximum" in code
    assert "(value - byDefault) * 65536 / (byDefault - minimum)" in code
    assert "delta += static_cast<float>(scalar * value);" in code and "std::lround(delta)" in code
    assert "static_cast<float>(*units) + delta) + 0.5)" in code and "auto gx = gxAdvanceUnits(*face, glyph);" in code
    assert "auto coordinates = instanceCoordinates(face);" in code  # Apple kern variations
    assert "hb_font_set_var_coords_normalized(hbFont.get()" in code and "compositeGlyph(*face, glyph) ? 1 : 64" in code
    assert "glyphBounds.move(0, complexTextRun->ldsPenY(glyphIndex));" in code and "LDSCoreText::crossStream(*typeface)" in code
    assert "|| ldsComplex)) {" in code and "for (size_t runIndex = runCount; runIndex--;)" in code
    assert "kCoreTextCompositeRanges[] = {" in code and "{0x980, 0x9FD, 16}," in code
    assert "ldsWithNamedInstance(WTF::move(hidden), chosen->index >> 16)" in code
    assert "for (const char* key : { FC_FULLNAME, FC_POSTSCRIPT_NAME })" in code  # by PostScript name, blank for blank
    assert "!FcStrCmpIgnoreCase(value, reinterpret_cast<const FcChar8*>(name.data()))" in code
    assert "LDS-Features: coretext_gx_arithmetic" in patch and "coretext_gx_arithmetic" in webkit.MANIFEST_FEATURES

    def f32(x):
        return struct.unpack("f", struct.pack("f", x))[0]

    def coordinate(value, minimum, default, maximum):  # all 16.16 but value; Safari's 4-decimal clamp first
        value = min(max(value, math.trunc(minimum / 6.5536) / 10000), math.trunc(maximum / 6.5536) / 10000)
        if abs(value - default / 65536) < 1e-4:
            return 0
        v = min(max(math.trunc(value * 65536), minimum), maximum)
        q = abs(v - default) * 65536 // ((maximum - default) if v > default else (default - minimum))
        return ((q if v > default else -q) + 2) >> 2

    wdth = (40632, 65536, 85197)  # Skia's on macOS 27.2
    assert coordinate(0.75, *wdth) == -10779 and coordinate(1.125, *wdth) == 6827 and coordinate(1.3, *wdth) == 16383
    assert coordinate(0.9999, *wdth) == 0 and coordinate(1 + 7 / 65536, *wdth) == 6  # CoreText's outline points
    # 'e'+'f' at font-stretch 112.5%: the kern variation subtable's 12 at CoreText's 6827 / 16384, toward zero
    assert math.trunc(12 * 6827 / 16384) == 5 and math.trunc(12 * (0.125 / 0.3000030517578125)) == 4
    # 'H' at CSS 100 (wght clamped to its minimum) and 75%: hmtx 1599, its advance point's deltas -100, -615, -354
    scalar = 10779 / 16384
    total = f32(f32(f32(-100.0) + f32(scalar * -615)) + f32(scalar * -354))
    assert 1599 + int(math.copysign(math.floor(abs(total) + 0.5), total)) == 861  # CoreText's; FreeType's 862
    # a composite's position: 1223 + 142.49993896484375 is 1365.5 in float, rounded half up (CoreText's 1366)
    assert math.floor(f32(1223 + 142.49993896484375) + 0.5) == 1366 and 1223 + math.floor(142.49993896484375 + 0.5) == 1365


def test_a_safari_identitys_complex_text_takes_coretexts_run_advances():
    """0095: a CTRun gives a variable face's glyph its advance in units as a float (8162 of 8162 .SF
    Arabic runs on macOS 27.2), CTFontGetAdvancesForGlyphs in double; Safari's complex text (Arabic) takes the run's:
    U+0620 after system-ui at CSS 700 and 20 px 13.891596794128418, at 300 and 40 px 24.476383209228516."""
    name = "0095-lds-coretext-run-advances.patch"
    patch = (NATIVE / "patches" / name).read_text()
    assert set(pt.parse(patch)) == {"Source/WebCore/platform/graphics/skia/LDSCoreText.h"}
    code = "\n".join(ADDED[name])
    assert "(run && !sfns ? static_cast<float>(*units + track) : *units + track) * (size / *upem)" in code
    assert "exactAdvance(font, glyph, true, true)" in code
    assert "LDS-Features: coretext_run_advances" in patch and "coretext_run_advances" in webkit.MANIFEST_FEATURES

    def f32(x):
        return struct.unpack("f", struct.pack("f", x))[0]

    for units, size, safari, font in ((1422.4995727539062, 20, 13.891596794128418, 13.891597747802734),
                                      (1253.190743111074, 40, 24.476383209228516, 24.476381301879883)):  # fmt: skip
        assert f32(f32(units) * (size / 2048)) == safari and f32(units * (size / 2048)) == font


def test_an_apple_devices_webaudio_runs_apples_libm_and_fused_multiply_adds():
    """0090: a DynamicsCompressorNode's reduction is -20.538288116455078 on x86-64 and -20.538284301757812 on Apple
    M-series Macs (a value fingerprinting pages keep). Apple's float libm (exp10f, log10f, expf, powf, asinf, sinf,
    exp2f, log2f) is not correctly rounded, and clang fuses every contracted a * b + c on arm64: LDS_AUDIO_DSP=apple
    (0026's) runs kernels with macOS's results and, on an x86-64 CPU with FMA, the compressor's, oscillator's and analyser's bodies
    compiled with target("fma"). The tables follow from first principles (apple_libm_tables.py --webkit writes the
    patch's LDSAppleLibmTables.h); only the polynomial coefficients are literals."""
    name = "0090-lds-audio-apple-arithmetic.patch"
    patch = (NATIVE / "patches" / name).read_text()
    diff = pt.parse(patch)
    libm = "\n".join(diff["Source/WebCore/platform/audio/LDSAppleLibm.h"][1])
    for fn in ("exp10f", "exp2f", "expf", "log10f", "log2f", "powf", "sinf", "cosf", "asinf"):
        assert f"inline float {fn}(float" in libm, fn
    coefficients = re.findall(r"-?0x1\.[0-9a-f]{11,13}p[-+]\d+", libm)
    assert len(coefficients) == 33  # exp, log10, log2, powf, sin, cos and both asin polynomials: the rest is computed
    spec = importlib.util.spec_from_file_location("apple_libm_tables", REPO / "native/chromium/tools/apple_libm_tables.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)  # type: ignore[union-attr]
    tables = "\n".join(diff["Source/WebCore/platform/audio/LDSAppleLibmTables.h"][1]) + "\n"
    assert tables == gen.header(webkit=True)
    assert "{0x1.6c16c16c16c17p+0, -0x1.042bd4b9a7c99p+6}," in tables  # powf's first entry: 1/c, 128 log2(c)
    utilities = "\n".join(diff["Source/WebCore/platform/audio/AudioUtilities.h"][1])
    assert "return ldsAppleDecibelsToLinear(decibels);" in utilities
    assert '#define LDS_AUDIO_FUSED_FUNCTION __attribute__((target("fma"), flatten))' in utilities
    code = "\n".join(ADDED[name])
    for fused in ("DynamicsCompressorKernel::processFused", "OscillatorNode::processFused",
                  "RealtimeAnalyser::doFFTAnalysisFused"):
        assert f"LDS_AUDIO_FUSED_FUNCTION void {fused}(" in code, fused
    assert 'value && std::string_view(value) == "apple"' in code and "LDS_AUDIO_DSP" in code
    assert "LDS-Features: audio_arith_apple" in patch and "audio_arith_apple" in webkit.MANIFEST_FEATURES


def test_an_apple_devices_webaudio_runs_accelerates_fft_window_cos_and_vdbcon():
    """0108: with LDS_AUDIO_DSP=apple the GStreamer ports' FFTFrame runs vDSP_fft_zrip as an Apple M4 or later does
    (path A, 1024-32768 points, both ways), RealtimeAnalyser's Blackman window takes macOS's cos and its magnitude
    Apple's hypot, getFloatFrequencyData vDSP_vdbcon; the routines are compiled apart, never contracted."""
    name = "0108-lds-audio-vdsp.patch"
    patch = (NATIVE / "patches" / name).read_text()
    diff = pt.parse(patch)
    audio = "Source/WebCore/platform/audio/"
    assert set(diff) == {f"{audio}LDSAppleVDSP.h", f"{audio}LDSAppleVDSP.cpp", f"{audio}VectorMath.cpp",
                         f"{audio}gstreamer/FFTFrameGStreamer.cpp", "Source/WebCore/Modules/webaudio/RealtimeAnalyser.cpp",
                         "Source/WebCore/Sources.txt"}  # fmt: skip
    code = "\n".join(ADDED[name])
    assert "platform/audio/LDSAppleVDSP.cpp @no-unify" in code  # compiled apart: never contracted
    assert "#pragma clang fp contract(off)" in code
    assert "LDSAppleVDSP::fftZrip(realData.data(), imagData.data(), m_log2FFTSize, true)" in code
    assert "LDSAppleVDSP::fftZrip(realData.data(), imagData.data(), m_log2FFTSize, false)" in code
    assert "LDSAppleVDSP::cos(2 * std::numbers::pi * x)" in code and "LDSAppleVDSP::cos(4 * std::numbers::pi * x)" in code
    assert "std::sqrt(c.real() * c.real() + c.imag() * c.imag())" in code
    assert "return LDSAppleVDSP::linearToDecibels(" in code and "LDS-Features: audio_vdsp_apple" in patch
    assert "audio_vdsp_apple" in webkit.MANIFEST_FEATURES


def test_a_safari_identitys_arabic_marks_are_shaped_by_the_prefixs_harfbuzz_as_coretext():
    """The prefix's own HarfBuzz 15.2.0 (build.sh, lib/libharfbuzz.so.0; Windows
    win/ports/harfbuzz) with native/webkit/harfbuzz's patch, which changes nothing unless the web process has
    LDS_CORETEXT=mac (a Safari identity): UAX #53's mark order under morx, a reordered cluster without the optional
    ligature selectors (AAT 3-21, OpenType liga/clig/dlig/hlig), morx machines that skip deleted glyphs, CGJ dropped
    before morx, an Arabic morx font's own mark advances, no AAT pair kerning across a mark. Glyphs against CoreText on
    macOS 27.2: 18 AAT fonts, 20 966 strings, 4009 off -> 0; 4 OpenType fonts, 4196 strings, 396 -> 10."""
    patch = (NATIVE / "harfbuzz/0001-lds-coretext-marks.patch").read_text()
    files = {"src/hb-buffer.hh", "src/hb-ot-shape-normalize.cc", "src/hb-ot-shape.cc", "src/hb-ot-shape.hh", "CMakeLists.txt",
             "src/hb-aat-layout-common.hh", "src/hb-aat-layout-morx-table.hh", "src/hb-aat-layout-kerx-table.hh", "src/hb-kern.hh"}
    assert set(re.findall(r"^\+\+\+ b/(\S+)", patch, re.M)) == files
    assert 'getenv ("LDS_CORETEXT"); return v && (!strcmp (v, "mac") || !strcmp (v, "ios"))' in patch  # keyed: off it is the release
    assert "hvgl" not in patch.lower()  # clean room: no part of HarfBuzz's reverted hvgl
    assert "_hb_ot_shaper_arabic.reorder_marks (plan, buffer, i, end)" in patch and "setting >= 3 && setting <= 21" in patch
    assert "set_target_properties(harfbuzz PROPERTIES SOVERSION 0)" in patch  # libharfbuzz.so.0, as the host's
    block = BUILD.split("\nHB_VERSION=", 1)[1].split("\nfi\n", 1)[0]
    assert block.startswith("15.2.0\n") and re.search(r"^HB_SHA256=[0-9a-f]{64}", block, re.M)
    assert "sha256sum -c" in block and '"$HERE"/harfbuzz/*.patch' in block and "--fuzz=0" in block
    for flag in ("-DBUILD_SHARED_LIBS=ON", "-DHB_HAVE_FREETYPE=ON", "-DHB_HAVE_GLIB=ON", "-DHB_HAVE_GRAPHITE2=ON"):
        assert flag in block, flag  # every interop the host's library exports, which GTK and FreeType call
    assert 'cp -a "$HB"/build/libharfbuzz.so.0 "$ROOT/lib/"' in BUILD and "NAMES+=(coretext_marks)" in BUILD
    assert "coretext_marks" in webkit.MANIFEST_FEATURES
    port = NATIVE / "win/ports/harfbuzz"
    portfile = (port / "portfile.cmake").read_text()
    import hashlib
    import json as _json

    pinned = re.search(r"set\(LDS_HB_PATCH_SHA256 ([0-9a-f]{64})\)", portfile).group(1)
    assert pinned == hashlib.sha256((NATIVE / "harfbuzz/0001-lds-coretext-marks.patch").read_bytes()).hexdigest()
    assert _json.loads((port / "vcpkg.json").read_text())["version"] == "15.2.0" and "fix-win32-build.patch" in portfile
    assert "lds-harfbuzz" in portfile and "coretext_marks" in (NATIVE / "win/manifest.py").read_text()


def test_system_font_by_name_falls_back_as_helvetica_for_a_safari_identity():
    """0099: "System Font" (SFNS.ttf's family) by name is a typeface of its own whose fallback is an
    ordinary sans face's (Helvetica's walk on macOS 27.2), not system-ui's cascade; system-ui keeps the cascade."""
    name = "0099-lds-coretext-system-font-family.patch"
    patch = (NATIVE / "patches" / name).read_text()
    assert set(pt.parse(patch)) == {"Source/WebCore/platform/graphics/skia/FontCacheSkia.cpp"}
    code = "\n".join(ADDED[name])
    assert 'startsWithLettersIgnoringASCIICase(family, "system font"_s)' in code
    assert "LDSCoreText::isSystemFont(*face) && !ldsNamedSystemFaces().contains(face->uniqueID())" in code
    assert "ldsNamedSystemFaces().insert(typeface->uniqueID())" in code
    assert "LDS-Features: coretext_system_font_family" in patch and "coretext_system_font_family" in webkit.MANIFEST_FEATURES


def test_phone_device_pixel_ratio_leaves_the_page_scale_out_as_ios():
    """0100: with 0015's fixed layout a page without a viewport meta is scaled to the device width in
    WebCore, whose main frame frameScaleFactor() is that page scale; devicePixelRatio leaves it out (iOS delegates the
    scale: 3 on an iPhone, not 1.19), only for the main frame and only with LDS_MOBILE_VIEWPORT=1."""
    name = "0100-lds-mobile-device-pixel-ratio.patch"
    patch = (NATIVE / "patches" / name).read_text()
    assert set(pt.parse(patch)) == {"Source/WebCore/page/LocalDOMWindow.cpp"}
    code = "\n".join(ADDED[name])
    assert 'getenv("LDS_MOBILE_VIEWPORT")' in code and '!strcmp(value, "1")' in code
    assert "frame->isMainFrame() && ldsMobileViewport() ? 1.0f : frame->frameScaleFactor()" in code
    assert "frameScale * frame->pageZoomFactor()" in code


def _weight_ranges(header: str) -> list[tuple[int, bool, int, int, int]]:
    """(weight, large, first, last, face) rows of a fallback_tables.py weights header."""
    rows = re.findall(r"\{(\d+), (true|false), 0x([0-9A-F]+), 0x([0-9A-F]+), (\d+)\}", header)
    return [(int(w), large == "true", int(a, 16), int(b, 16), int(f)) for w, large, a, b, f in rows]


def test_a_safari_identitys_fallback_follows_the_text_weight_as_coretext_copies_it():
    """0101: a PingFang fallback face is CoreText's cascade font copied with the CSS weight's wght, tracked
    only when the copy is another instance (hvglFallbackTracked); Han after system-ui in .PingFang UI SC's Text face by
    its PostScript name; the system font's walks per weight (the generated table: sorted, Safari's single band, no
    .CJK Symbols Fallback SC, every face index valid)."""
    name = "0101-lds-coretext-fallback-weights.patch"
    patch = (NATIVE / "patches" / name).read_text()
    files = pt.parse(patch)
    skia = "Source/WebCore/platform/graphics/skia/"
    assert set(files) == {skia + "FontCacheSkia.cpp", skia + "LDSCoreText.h", skia + "LDSCoreTextWeightFallback.h"}
    code = "\n".join(ADDED[name])
    assert "std::clamp(static_cast<float>(description.weight()), axis.min, axis.max)" in code
    assert "LDSCoreText::hvglFallbackTracked(varied->uniqueID(), changed)" in code
    assert "return ldsHvglAtTextWeight(cache, description, font.releaseNonNull());" in code
    assert 'ldsFaceByPostScriptName(".PingFangUITextSC-Regular")' in code
    assert "LDSCoreText::coreTextWeightFace(static_cast<int>(description.weight()), false, character)" in code
    assert 'familyName(face).starts_with(".PingFang UI")' in code
    table = "\n".join(files[skia + "LDSCoreTextWeightFallback.h"][1])
    faces = re.findall(r'\{"([^"]*)", "([^"]*)"\}', table)
    rows = _weight_ranges(table)
    assert rows == sorted(rows) and all(a <= b and f < len(faces) for _w, _l, a, b, f in rows)
    assert {w for w, *_ in rows} <= {100, 200, 300, 500, 600, 700, 800, 900} and not any(large for _w, large, *_ in rows)
    assert ".CJK Symbols Fallback SC" not in {f for f, _ps in faces}
    for feature in ("coretext_fallback_variations", "coretext_pingfang_ui", "coretext_weight_fallback"):
        assert feature in patch.split("LDS-Features:")[1].split("\n")[0] and feature in webkit.MANIFEST_FEATURES


def test_no_renderbuffer_format_lists_more_samples_than_the_devices_max_samples():
    """0102: with LDS_WEBGL_LIMITS, ANGLE's per-format sample counts of a WebGL context end at its
    MAX_SAMPLES (0018 lowered it, SwiftShader's 16 stayed: the collector's gpu_caps), after Context::updateCaps' loop,
    which an extension enabled later runs again; the limit is the one webkit.caps_env sends."""
    name = "0102-lds-webgl-samples.patch"
    patch = (NATIVE / "patches" / name).read_text()
    assert set(pt.parse(patch)) == {"Source/ThirdParty/ANGLE/src/libANGLE/Context.cpp"}
    code = "\n".join(ADDED[name])
    assert 'if (mWebGLContext && !LdsItems("LDS_WEBGL_LIMITS", ",").empty())' in code
    assert "n <= static_cast<GLuint>(std::max(caps->maxSamples, 0))" in code and "n *= 2" in code
    assert "formatCaps.sampleCounts = formatCaps.sampleCounts & upToMax;" in code
    hunk = patch.split("\n@@ ", 1)[1]
    assert hunk.index("textureCaps->insert(sizedInternalFormat, formatCaps);") < hunk.index("upToMax")
    assert hunk.index("upToMax") < hunk.index("If program binary is disabled")  # still in updateCaps
    env = webkit.caps_env({"limits": {"MAX_SAMPLES": 4, "MAX_TEXTURE_SIZE": 16384}})
    assert "MAX_SAMPLES=4" in env["LDS_WEBGL_LIMITS"].split(",")


def test_a_safari_identitys_system_font_is_its_instance_at_the_css_weight_and_width():
    """0107: Safari 27.2 copies the system font's instance with wght at the CSS weight and wdth at
    CSS's width (UnrealizedCoreTextFont::realize); LDS drew the instance's own position and, at 200, 800 and 900,
    fontconfig's wider instance; Safari's design generics (ui-serif's New York) the same. Not for "System Font" by name
    (0099); the feature is in the manifest's list."""
    code = "\n".join(ADDED["0107-lds-coretext-system-weight.patch"])
    assert "} else if (systemWeight) {" in code
    assert "set(SkSetFourByteTag('w', 'g', 'h', 't'), weight);" in code
    assert "set(SkSetFourByteTag('w', 'd', 't', 'h'), width);" in code
    assert "!system && !design, (system || design) && !namedSystemFont);" in code
    assert 'equalLettersIgnoringASCIICase(family, "ui-serif"_s)' in code
    assert "coretext_system_wght" in webkit.MANIFEST_FEATURES


def test_webkit_release_pins_agree_with_the_platform_recipes():
    version = dict(ln.split("=", 1) for ln in (NATIVE / "VERSION").read_text(encoding="utf-8").splitlines() if "=" in ln)
    assert version["WEBKITGTK_VERSION"] == "2.54.5" and version["DEBIAN_VERSION"] == "2.54.5-1"
    tag = "webkitgtk-" + version["WEBKITGTK_VERSION"]
    assert f"[string]$Tag = '{tag}'" in (NATIVE / "win/setup.ps1").read_text(encoding="utf-8")
    assert f"--branch {tag} " in README


@pytest.mark.skipif(sys.platform == "win32", reason="Linux package selection uses bash")
@pytest.mark.parametrize("missing", ["", "libx264", "libx265"])
@pytest.mark.parametrize("x264, x265", [("libx264-164", "libx265-215"), ("libx264-165", "libx265-216")])
def test_runtime_packages_use_the_encoder_dependencies_of_the_plugins(x264, x265, missing):
    """The H.264 and HEVC encoders' package names change with each release: they come from their plugins' packages."""
    block = BUILD[BUILD.index("RUNTIME_DEBS=(") : BUILD.index("RUNTIME_PLUGINS=(")]
    script = """
set -euo pipefail
apt-cache() {
  case "$*" in
    "depends gstreamer1.0-plugins-ugly") printf 'gstreamer1.0-plugins-ugly\\n  Depends: libc6\\n  Depends: %s\\n' "$x264" ;;
    "depends gstreamer1.0-plugins-bad") printf 'gstreamer1.0-plugins-bad\\n  Depends: libc6\\n  Depends: %s\\n' "$x265" ;;
    *) return 1 ;;
  esac
}
""" + block + 'printf "%s\\n" "${RUNTIME_DEBS[@]}"'
    names = {"x264": "" if missing == "libx264" else x264, "x265": "" if missing == "libx265" else x265}
    result = subprocess.run(["bash", "-c", script], env={**os.environ, **names}, text=True, capture_output=True)
    if missing:
        assert result.returncode == 1 and f"could not find {missing}" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert [p for p in result.stdout.splitlines() if p.startswith("libx26")] == [x264, x265]


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("c++"), reason="Linux C++ header probe")
@pytest.mark.parametrize("cached", [None, "other patches", "these patches"])
@pytest.mark.parametrize("invalid", [None, "proto", "io", "role"])
def test_librice_requires_usable_declarations_before_accepting_the_cache(tmp_path, cached, invalid):
    include = tmp_path / "root/include/rice"
    include.mkdir(parents=True)
    proto = "struct RiceAgent; struct RiceAddress; RiceAgent* rice_agent_new(bool, bool);"
    if invalid != "proto":
        proto += " RiceAddress* rice_address_new_from_string(const char*);"
    if invalid != "role":  # native/webkit/rice adds it
        proto += " void rice_agent_set_controlling(const RiceAgent*, bool);"
    io = "struct RiceSockets; RiceSockets* rice_sockets_new_with_notify(void*, void*, void*);"
    (include / "rice-proto.h").write_text(proto)
    (include / "rice-io.h").write_text("/* RiceSockets */" if invalid == "io" else io)
    patches = b"".join(p.read_bytes() for p in sorted((NATIVE / "rice").glob("*.patch")))
    current = f"0.4.3 {hashlib.sha256(patches).hexdigest()}\n"
    stamp = tmp_path / ".done"
    if cached:
        stamp.write_text(current if cached == "these patches" else "0.4.3 0\n")
    # Replace just the download and cargo loop with the headers above. Exercise both sides of the cache guard.
    block = BUILD.split('RICE="$DEPS/rice"\n', 1)[1].split("export PKG_CONFIG_PATH=", 1)[0]
    guard, build = block.split('\n  [ -d "$HOME/.cargo/bin" ]', 1)
    script = "set -euo pipefail\n" + guard + "\n  echo built\n" + build.split("\n  done\n", 1)[1]
    env = {**os.environ, "RICE": str(tmp_path), "RICE_VERSION": "0.4.3", "HERE": str(NATIVE), "DEST": str(tmp_path / "opt")}
    result = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True)
    assert result.returncode == (1 if invalid else 0), result.stderr
    assert (result.stdout == "built\n") == (cached != "these patches")
    assert (stamp.read_text() if stamp.exists() else None) == (None if invalid else current)
    if invalid:
        assert "librice header check failed" in result.stderr


def test_an_older_librice_in_the_prefix_stops_the_build(tmp_path):
    """The run path of the binaries is the prefix: its librice is the one the build's own programs load."""
    library = tmp_path / "lib/librice-proto.so.0"
    library.parent.mkdir()
    guard = BUILD[BUILD.index('if [ -e "$DEST/lib/librice-proto.so.0" ]') :].split("\nfi\n", 1)[0] + "\nfi\n"
    for text, code in (("rice_agent_new", 1), ("rice_agent_new rice_agent_set_controlling", 0)):
        library.write_text(text)
        result = subprocess.run(["bash", "-c", guard], env={**os.environ, "DEST": str(tmp_path)}, text=True, capture_output=True)
        assert result.returncode == code, result.stderr


def test_relay_environment_and_lookup_socket_contract():
    """Only an absent variable allows direct ICE. DNS replies must come from the relay socket."""
    network = "\n".join(ADDED["0009-lds-webrtc-network.patch"])
    cocoa = (NATIVE / "mac/patches/0017-lds-webrtc-relay-cocoa.patch").read_text()
    for source in (network, cocoa):
        parser = source.split('getenv("LDS_WEBRTC_UDP_RELAY");', 1)[1]
        assert parser.splitlines()[1].lstrip("+ ") == "if (!value)"
        assert "value_or(0)" in parser.split("}();", 1)[0]
    assert "return value != nullptr;" in network
    lookup = network.split("ldsRelayLookup(", 1)[1].split("ldsAddRelaySocket(", 1)[0]
    assert "if (!relay ||" in lookup
    assert lookup.index("g_socket_connect(") < lookup.index("g_socket_send(") < lookup.index("g_socket_receive(")


def test_ice_addresses_keep_socket_and_tls_names_separate():
    """The socket needs IPv6 brackets, the TLS verifier needs the bare literal and each endpoint keeps its name."""
    stun = "\n".join(ADDED["0009-lds-webrtc-network.patch"])
    assert "host.contains(':') && !host.startsWith('[')" in stun
    assert """makeString('[', host, "]:"_s, port)""" in stun
    tls = "\n".join(ADDED["0083-lds-webrtc-turn-tls.patch"])
    assert "bracketed ? host.substring(1, host.length() - 2) : host" in tls
    assert "ldsTlsNames.add(" in tls and "ldsTlsNames.set(" not in tls
    assert "if (!entry.isNewEntry && entry.iterator->value != name)\n            return;" in tls
    assert "ldsTlsNames.get(to).isolatedCopy()" in tls
    query = "\n".join(ADDED["0065-lds-turn-url-query.patch"])
    assert query.count('equalIgnoringASCIICase(key, "transport"_s)') == 3
    assert "String transport;" in query


def test_capture_fallback_uses_the_runners_utf8_labels():
    env = webkit.device_env({"capture_devices": [("camera", "Kamera přední", "user")]})
    assert env["LDS_CAPTURE_DEVICES"] == "camera:Kamera přední:user"
    code = "\n".join(ADDED["0056-lds-capture-files.patch"])
    assert 'if (const char* value = getenv("LDS_CAPTURE_DEVICES"))' in code
    assert 'if (getenv("LDS_CAPTURE_LIST"))\n        return { };' in code
    assert "return ldsCaptureDevices(String::fromUTF8(value));" in code
    assert "item.splitAllowingEmptyEntries(':')" in code


def test_safe_area_keeps_empty_fields_for_validation():
    device = {"safe_area": {"auto": [0, 0, 0, 0], "cover": [10, 0, 12, 0]}}
    assert webkit.device_env(device)["LDS_SAFE_AREA_INSETS"] == "auto:0,0,0,0;cover:10,0,12,0"
    code = "\n".join(ADDED["0015-lds-mobile-viewport.patch"])
    assert "group.substring(colon + 1).splitAllowingEmptyEntries(',')" in code
    assert "StringView::fromLatin1(value).splitAllowingEmptyEntries(';')" in code


def test_rice_bases_match_both_address_families():
    code = "\n".join(ADDED["0082-lds-webrtc-tcp.patch"])
    assert "if (riceAddresses.isEmpty())\n        return FALSE;" in code
    assert "gatheredAddresses.add({ ldsWithHost(ldsPlaceholderHost6, address), RTCIceProtocol::Udp }" in code
    assert "for (auto host : { ldsPlaceholderHost, ldsPlaceholderHost6 })" in code
    assert "rice_address_get_family(address.get()) != rice_address_get_family(server.get())" in code
    for peer in ("from", "data->to"):
        assert f"ldsWithHost({peer}.startsWith('[') ? ldsPlaceholderHost6 : ldsPlaceholderHost," in code


def hyphenation():
    spec = importlib.util.spec_from_file_location("lds_hyphenation", NATIVE / "hyphenation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hyphenation_patterns_are_merged_into_every_pattern_that_ends_with_them():
    """libhyphen applies one pattern at each letter, the longest beginning's: "ab" has to be in "cab", and in "xab", which
    only begins the pattern "xabz". A pattern with "/" and the settings stay as they are, each level is merged alone."""
    module = hyphenation()
    assert module.merged(["a1b", "2ca3b", "x4abz"]) == ["a1b", "2ca3b", "xa1b", "x4abz"]
    assert module.merged(["1a", "a2"]) == ["1a2"]
    text = "% note\nLEFTHYPHENMIN 2\n1b\nNEXTLEVEL\n1c\nab1c\nd1/e=,1,1\n"
    assert module.prepared(text) == "LEFTHYPHENMIN 2\n1b\nNEXTLEVEL\nd1/e=,1,1\nab1c\n1c\n"
    text = module.prepared("LEFTHYPHENMIN 2\n1c\nab2c\n")
    assert text == "LEFTHYPHENMIN 2\nab2c\n1c\n"  # the higher value wins in the merged one
    assert module.prepared(text) == text


def test_the_prefix_ships_each_dictionary_it_offers_with_its_terms():
    module = hyphenation()
    shipped = {*module.DEBIAN, *module.TEX}
    offered = set(re.findall(r'"([a-z]{2}_[A-Z]{2})"_s', "\n".join(ADDED[next(n for n in ADDED if n.startswith("0122"))])))
    assert len(shipped) == 21 and offered <= shipped, offered - shipped
    for lang in ("en-us", "pl", "ru"):
        assert lang in re.search(r"for l in ([a-z -]+); do install .*COPYRIGHT", BUILD)[1].split()
    for name in module.TEX:
        assert f"hyph_{name}.dic: Copyright" in BUILD


def test_webcodecs_uses_the_safari_platform_switch():
    features = {"safari_platform", "safari_webcodecs"}
    assert "safari_webcodecs" in webkit.MANIFEST_FEATURES
    for platform in ("mac", "iphone", "ipad"):
        device = {"safari_platform": platform}
        assert webkit.device_env(device, features)["LDS_SAFARI_PLATFORM"] == platform
        assert "LDS_SAFARI_PLATFORM" not in webkit.device_env(device, {"safari_webcodecs"})
    assert "LDS_SAFARI_PLATFORM" not in webkit.device_env({}, features)


def test_safari_messages_follow_the_platform_selected_for_the_process():
    assert "safari_messages" in webkit.MANIFEST_FEATURES
    features = {"safari_platform", "safari_messages"}
    for platform in ("mac", "iphone", "ipad"):
        device = {"safari_platform": platform}
        assert webkit.device_env(device, features)["LDS_SAFARI_PLATFORM"] == platform
        assert "LDS_SAFARI_PLATFORM" not in webkit.device_env(device, {"safari_messages"})
    assert "LDS_SAFARI_PLATFORM" not in webkit.device_env({"webgpu": True}, features)
