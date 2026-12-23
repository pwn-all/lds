"""Contract tests over the text of the Chromium patch series (native/chromium/patches), without a build (N1).

Every patch declares its build features and is a well-formed diff; the series applies to pristine sources with no
fuzz and no offset; every --lds-* switch a patch reads is checked at startup (patch 0014's rows and the chain tables
of patch 0019: an unknown one stops the browser with exit 64) and reaches every child process from the one hook in
child_process_launcher.cc; the README's switch table, the backend's switches and the noise model's invariants agree
with the patches. Data-driven: a new patch or switch is covered without editing this file.
"""

import importlib.util
import inspect
import os
import re
from collections import Counter
from pathlib import Path

import pytest

from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.support import lds_noise_model as M

REPO = Path(__file__).resolve().parents[2]
NATIVE = REPO / "native/chromium"
_spec = importlib.util.spec_from_file_location("patchtool", NATIVE / "patchtool.py")
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)

SERIES = pt.series()
DIFFS = {p.name: pt.parse(p.text) for p in SERIES}
VERSION = dict(ln.split("=", 1) for ln in (NATIVE / "VERSION").read_text(encoding="utf-8").split())["CHROMIUM_VERSION"]
SWITCH = re.compile(r'"(lds-[a-z0-9-]+)"')
CHECKS = "content/app/lds_switches.h"  # the startup check (switch_validation): its literals are the known switches
# switch_tables (patch 0019): each chain's rows in its own file, `{.name = "lds-..."}`, changed only by its patches
# 0056 (SB5) widens two of chain P's checks, lds-libm and lds-audio-arch, with the values it adds (cr, arm64-apple)
TABLES = {"g": (*range(20, 30), 148, 164, 182, 185), "p": (*range(30, 40), 56),
          "c": (*range(40, 100), 104, 130, 134, 136, 140, 190, 191, 193, 194, 199)}  # fmt: skip
# tree c; 0130, 0134, 0190: rows at the end of kSwitchesScreens (0041's table of rows added after the chain was written)
TABLE = re.compile(r"content/app/lds_switches_([gpc])\.inc")
ROW = re.compile(r'\.name = "(lds-[a-z0-9-]+)"')
HOOK = "content/browser/child_process_launcher.cc"  # child_switches: every --lds-* switch to every child
# the per-process switch lists the hook replaced (renderer, GPU, utility such as the network service)
PER_PROCESS_LISTS = ("render_process_host_impl.cc", "gpu_process_host.cc", "utility_process_host.cc")


def literals(lines: list[str]) -> set[str]:
    return {s for ln in lines for s in SWITCH.findall(ln)}


def readers() -> dict[str, set[str]]:
    """{switch: names of the patches whose code reads it}, outside the startup check, its tables and the gtest target
    (patch 0017, lds/)."""
    out: dict[str, set[str]] = {}
    for name, files in DIFFS.items():
        for path, (_new, added) in files.items():
            if path == CHECKS or TABLE.fullmatch(path) or path.startswith("lds/") or path.endswith("_unittest.cc"):
                continue
            for s in literals(added):
                out.setdefault(s, set()).add(name)
    return out


def table_lines() -> list[tuple[str, str, str]]:
    """(chain, patch, line) of every line the patches add to the chains' tables."""
    return [(TABLE.fullmatch(path)[1], name, ln) for name, files in DIFFS.items()
            for path, (_n, added) in files.items() if TABLE.fullmatch(path) for ln in added]  # fmt: skip


READERS = readers()
HEADER = {
    s for files in DIFFS.values() for path, (_n, added) in files.items() if path == CHECKS for s in literals(added)
}
ROWS = [s for _c, _p, ln in table_lines() for s in ROW.findall(ln)]
FEATURES = Counter(f for p in SERIES for f in p.features)
# The platform layers (win/patches, mac/patches) apply over the series on their OS: a switch a layer adds (its row in a
# chain's table, its readers there) and a feature it declares count as the series' (win-0033: lds-font-render, feature
# font_render_system). Each layer is its OS's own, so two layers may declare one feature or row.
LAYERS = [p for os_ in ("win", "mac") for p in pt.series(NATIVE / os_ / "patches")]
LAYER_DIFFS = {p.name: pt.parse(p.text) for p in LAYERS}
LAYER_FEATURES = {f for p in LAYERS for f in p.features}
LAYER_ROWS = {s for files in LAYER_DIFFS.values() for path, (_n, added) in files.items() if TABLE.fullmatch(path)
              for ln in added for s in ROW.findall(ln)}  # fmt: skip
for _name, _files in LAYER_DIFFS.items():
    for _path, (_n, _added) in _files.items():
        if not TABLE.fullmatch(_path):
            for _s in literals(_added) & LAYER_ROWS:
                READERS.setdefault(_s, set()).add(_name)
CHECKED = HEADER | set(ROWS) | LAYER_ROWS


def patch_with(feature: str) -> str:
    return next(p.name for p in SERIES if feature in p.features)


def readme_rows() -> list[tuple[list[str], str]]:
    """(switches, "Patched code" cell) of each row of native/chromium/README.md's switch table."""
    rows = []
    for line in (NATIVE / "README.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| `--lds-"):
            cells = line.split(" | ")
            rows.append((re.findall(r"--(lds-[a-z0-9-]+)", cells[0]), cells[1]))
    return rows


def test_the_series_is_there():
    assert len(SERIES) >= 14 and CHECKED and READERS


@pytest.mark.parametrize("patch", SERIES, ids=lambda p: p.name)
def test_each_patch_declares_its_features_and_is_a_well_formed_diff(patch):
    """build.sh writes the first line's features into lds-build.json; `patch` skips it as a header. Only a patch that
    adds no browser code (the gtest target `lds/` and its root BUILD.gn entry, patch 0017) declares none."""
    first, second = patch.text.split("\n", 2)[:2]
    assert first.startswith("LDS-Features:"), first
    assert patch.features or all(f == "BUILD.gn" or f.startswith("lds/") for f in DIFFS[patch.name]), first
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", f) for f in patch.features), patch.features
    assert second.startswith("--- "), "the diff starts on line 2"
    assert patch.text.endswith("\n") and "\r" not in patch.text
    assert pt.hunk_errors(patch.text) == []
    assert DIFFS[patch.name] and all(not f.startswith("/") and ".." not in f.split("/") for f in DIFFS[patch.name])


def test_the_readme_builds_no_feature_on_macos_that_every_mac_build_leaves_out():
    """section7-audio-stale-docs: the README called libm_cr built on macOS, which mac/manifest.py's NOT_ON_MAC keeps out
    of every Mac build (lds-build.json not_on_macos)."""
    spec = importlib.util.spec_from_file_location("mac_manifest", NATIVE / "mac/manifest.py")
    mac = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mac)  # type: ignore[union-attr]
    text = (NATIVE / "README.md").read_text(encoding="utf-8")
    for feature in mac.NOT_ON_MAC:
        for m in re.finditer(rf"\(features? [^()]*`{feature}`[^)]*", text):
            assert not re.search(r"built[^;)]*macOS", m.group(0)), m.group(0)


def test_no_feature_is_declared_twice():
    assert [f for f, n in FEATURES.items() if n > 1] == []


def test_one_patch_checks_every_switch_at_startup_and_copies_it_to_every_child():
    """child_switches and switch_validation (patch 0014): the copy is one loop over the browser's own switches."""
    name = patch_with("child_switches")
    assert name == patch_with("switch_validation") and CHECKS in DIFFS[name] and HOOK in DIFFS[name]
    hook = "\n".join(DIFFS[name][HOOK][1])
    assert re.search(r"ForCurrentProcess\(\)\s*->GetSwitches\(\)", hook), hook
    assert 'starts_with("lds-")' in hook and "AppendSwitchNative(name, value)" in hook
    assert "LdsSwitchError(" in "\n".join(DIFFS[name]["content/app/content_main_runner_impl.cc"][1])


@pytest.mark.parametrize("switch", sorted(READERS))
def test_every_switch_a_patch_reads_is_checked_at_startup(switch):
    """A switch the startup check does not know stops the browser (exit 64), whatever its reader does."""
    assert switch in CHECKED, f"{switch} (read by {sorted(READERS[switch])}) has no row in the startup check"


def test_the_startup_check_includes_the_three_chain_tables():
    """switch_tables (patch 0019): the header includes each chain's file, which defines that chain's table."""
    name = patch_with("switch_tables")
    header = "\n".join(DIFFS[name][CHECKS][1])
    for chain in TABLES:
        assert f'#include "content/app/lds_switches_{chain}.inc"' in header and f"kSwitches{chain.upper()}," in header
        new, added = DIFFS[name][f"content/app/lds_switches_{chain}.inc"]
        assert new and f"inline constexpr SwitchRow kSwitches{chain.upper()}[] = {{" in added


def test_each_chain_changes_only_its_own_table():
    """The chains' series merge without conflicts: a table changes in 0019 (empty) and in its chain's patches only."""
    for chain, patch, _ln in table_lines():
        assert patch == patch_with("switch_tables") or int(patch[:4]) in TABLES[chain], (chain, patch)


def test_no_switch_has_two_rows_and_a_table_names_only_checked_switches():
    """A second row of a switch is never reached; `.needs` names a switch the build knows."""
    assert [s for s, n in Counter(ROWS).items() if n > 1 or s in HEADER] == []
    assert {s for _c, _p, ln in table_lines() for s in SWITCH.findall(ln)} <= CHECKED


@pytest.mark.parametrize("switch", sorted(CHECKED))
def test_every_checked_switch_is_read_by_a_patch(switch):
    assert switch in READERS, f"{switch} is checked at startup but no patch reads it"


@pytest.mark.parametrize("patch", SERIES, ids=lambda p: p.name)
def test_no_patch_keeps_a_per_process_switch_list(patch):
    """With the hook every --lds-* switch reaches renderers, the GPU process and utility processes: a list entry would
    be a second way that can disagree with the first."""
    for path, (_new, added) in DIFFS[patch.name].items():
        if path.endswith(PER_PROCESS_LISTS):
            assert not literals(added) and not any("kLds" in ln for ln in added), (path, sorted(literals(added)))


# the reference README of this repository; a public export's native/chromium/README.md is the build guide only
reference_readme = pytest.mark.skipif(
    "| Switch (set by LDS)" not in (NATIVE / "README.md").read_text(encoding="utf-8"), reason="no reference README"
)


@reference_readme
def test_the_readme_table_lists_exactly_the_checked_switches():
    listed = [s for switches, _ in readme_rows() for s in switches]
    assert sorted(listed) == sorted(set(listed)) and set(listed) == CHECKED


def _files(cell: str) -> list[str]:
    out = []
    for ref in re.findall(r"`([^`]+)`", cell):
        if re.fullmatch(r"[\w./-]+\.(cc|h|idl|json5|mm)(/\.h)?", ref):
            out += [ref[:-3], ref[:-6] + ".h"] if ref.endswith(".cc/.h") else [ref]
    return out


def _names(ref: str, path: str) -> bool:
    if "/.../" in ref:
        head, tail = ref.split("/.../")
        return path.endswith("/" + tail) and f"/{head}/" in "/" + path
    return path == ref or path.endswith("/" + ref)


@pytest.mark.parametrize(("switches", "cell"), readme_rows(), ids=lambda v: v[0] if isinstance(v, list) else "")
def test_each_readme_row_names_files_its_patches_change(switches, cell):
    touched = {path for s in switches for name in READERS.get(s, ()) for path in {**DIFFS, **LAYER_DIFFS}[name]}
    assert _files(cell), cell
    assert [ref for ref in _files(cell) if not any(_names(ref, p) for p in touched)] == []


@reference_readme
def test_features_the_readme_names_are_declared():
    text = (NATIVE / "README.md").read_text(encoding="utf-8")
    named = {f for group in re.findall(r"features? ((?:`[a-z0-9_]+`(?:, | and | or )?)+)", text)
             for f in re.findall(r"`([a-z0-9_]+)`", group)}  # fmt: skip
    # build.sh adds proprietary_codecs and widevine from args.gn
    assert named and named - set(FEATURES) - LAYER_FEATURES <= {"proprietary_codecs", "widevine"}


def test_the_backend_knows_every_feature_the_series_and_its_layers_declare():
    """mac-0100's coretext_hvgl was in the Mac build's lds-build.json but in none of the backend's feature
    sets, so test_launch failed only on a Mac with that build installed; checked here on every host."""
    known = emulation.NATIVE_FEATURES | emulation.BUILD_ONLY_FEATURES | emulation.GATED_FEATURES
    assert (set(FEATURES) | LAYER_FEATURES) - known == set()


# Switches the backend passes only to a build that declares their feature (system text rendering on
# macOS and Windows, noise per surface); the patch that declares the feature adds the switch's row, so no build with
# switch_validation receives an unknown one (font_render_system: win-0033; noise_surfaces: 0079). PENDING: those whose
# patch is not written yet
GATED = {
    "lds-href-translate": "href_translate",
    "lds-ice-ports": "ice_ports",
    "lds-font-render": "font_render_system",
    "lds-noise-surfaces": "noise_surfaces",
    "lds-font-suffix-exclusions": "font_suffix_exclusions",
    "lds-icu-data": "icu_edge",  # the extended desktop archive installed by the Linux recipe
}
PENDING: dict[str, str] = {}


# V8's own flags the series defines (DEFINE_BOOL(lds_...) in flag-definitions.h): the backend passes them in --js-flags
# (patch 0115's --lds-arm64-frames), to V8, not to the startup check
V8_FLAGS = {f.replace("_", "-") for files in DIFFS.values() for path, (_new, added) in files.items()
            if path.endswith("flags/flag-definitions.h") for ln in added
            for f in re.findall(r"DEFINE_BOOL\((lds_[a-z0-9_]+)", ln)}  # fmt: skip


def test_the_backend_passes_only_switches_the_series_checks():
    """The backend must never pass an unknown --lds-* switch: a build with switch_validation would not start."""
    used = {
        (s, f.relative_to(REPO).as_posix())
        for f in (REPO / "backend").rglob("*.py")
        for s in re.findall(r"--(lds-[a-z0-9-]+)", f.read_text(encoding="utf-8"))
    }
    declared = set(FEATURES) | LAYER_FEATURES
    pending = {s for s, feature in PENDING.items() if feature not in declared}  # once declared, its row is required
    assert {s for s, feature in GATED.items() if feature in declared} <= CHECKED
    assert "lds-arm64-frames" in V8_FLAGS
    assert sorted(u for u in used if u[0] not in CHECKED | pending | V8_FLAGS) == []
    emitted = {f.split("=")[0] for f in emulation.native_flags(
        BrowserEnvironmentConfig(font_render="system", noise="profile", noise_seed="0" * 32, noise_surfaces=["audio"]),
        frozenset({"profile_noise"}))}  # fmt: skip
    assert not {f"--{s}" for s in GATED} & emitted  # never without the build's feature
    # and a launch hands the build's feature to native_flags (manager: NATIVE_FEATURES | GATED_FEATURES)
    assert set(GATED.values()) == emulation.GATED_FEATURES


# ---- noise invariants: the native noise rule is the reference model's, keyed by the profile only ---------------------


def _noise_patch() -> str:
    (name,) = READERS["lds-farbling-seed"]
    return name


def _added(name: str) -> str:
    return "\n".join(ln for _new, added in DIFFS[name].values() for ln in added)


def test_swiftshader_skips_only_depth_stencil_fetch_with_dynamic_rendering():
    """The depth/stencil fetch extension would reserve two of SwiftShader's eight input attachments."""
    patch = next(p for p in SERIES if "swiftshader_limits" in p.features)
    renderer = patch.text.partition("+++ b/third_party/angle/src/libANGLE/renderer/vulkan/vk_renderer.cpp\n")[2]
    updated = "\n".join(line[1:] for line in renderer.splitlines() if line.startswith((" ", "+")))
    condition = updated.partition("&mFeatures, supportsShaderFramebufferFetchDepthStencil,")[2].partition(");")[0]
    assert condition.strip().endswith("mFeatures.preferDynamicRendering.enabled && !isSwiftShader")


def test_noise_key_hash_and_rates_are_the_reference_models():
    code = _added(_noise_patch()).lower()
    label = re.search(r'b"(lds-noise/[^"]+)"', inspect.getsource(M.profile_key)).group(1)
    assert f'"{label}"' in code  # K = HMAC-SHA256(seed, label)
    for fn in (M.mix, M.pixel_key, M.audio_key):  # SplitMix64 and the pixel/audio domain separators
        for const in re.findall(r"0x[0-9A-Fa-f]{16}", inspect.getsource(fn)):
            assert const.lower() + "u" in code, (fn.__name__, const)
    rates = re.search(r"rule == ldsnoiserule::k2d \? (\d+) : (\d+)", code)
    assert rates and (int(rates[1]) + 1, int(rates[2]) + 1) == (M.S["2d"], M.S["webgl"])


def test_the_noise_key_has_no_site_frame_time_or_process_input():
    code = _added(_noise_patch())
    body = re.search(r"LdsFarblingKey\(\) \{\n(.*?)\n\}", code, re.S)
    of_seed = re.search(r"LdsFarblingKeyFor\(std::string_view hex\) \{\n(.*?)\n\}", code, re.S)  # shared with gtest
    assert body and "lds-farbling-seed" in body[1] and "LdsFarblingKeyFor(" in body[1]
    assert of_seed and "SignSha256" in of_seed[1]
    for text in (body[1], of_seed[1]):
        assert not re.search(r"Origin|KURL|Url|Frame|Worker|Time|Pid|ProcessId|Rand|rand\(", text), text


def test_noise_fails_closed_on_profile_noise():
    """A build whose noise had a per-site key (feature `farbling`) never gets a profile seed."""
    assert "profile_noise" in next(p.features for p in SERIES if p.name == _noise_patch())
    assert "farbling" not in FEATURES
    emulation = (REPO / "backend/lds/runtime/browser/emulation.py").read_text(encoding="utf-8")
    assert re.search(r'"profile_noise" in features:\n\s+flags\.append\(f"--lds-farbling-seed=', emulation)


@pytest.mark.parametrize(
    ("feature", "code"),
    [
        # Chrome on Android's sensor rates (60 Hz, magnetometer 10), not PlatformSensor's default 10 Hz
        ("sensors", "GetMaximumSupportedFrequency() override {\n    return GetSensorMaxAllowedFrequency(GetType());"),
        # every swallowed key gets its 229 keyup, also with rollover
        ("soft_keyboard", "base::flat_set<int> swallow_up;"),
        ("soft_keyboard", "if (!st.swallow_up.erase(key.windows_key_code)) {"),
        # a granted "nfc" reaches an idle reader instead of a missing binder (which kills the renderer)
        ("api_platform", "map->Add<device::mojom::NFC>(&LdsNfc::Create);"),
        # SC14: Blink's Android branch of KeyboardEvent (native key code VKEY_PROCESSKEY) asks the platform switch
        ("android_process_key", "if ((BUILDFLAG(IS_ANDROID) || lds::ApiPlatformIsAndroid()) &&"),
        # SC13: only the device's formats the page asks for (all of them when it names none) are decoded
        ("barcode_decoder", "options->formats.empty() ||\n          std::ranges::contains(options->formats,"),
        # zxing-cpp throws; the services that call it are built without exceptions: none may leave lds_zxing.cc
        ("barcode_decoder", "  } catch (...) {\n    out.clear();"),
        ("barcode_decoder", '"//build/config/compiler:no_exceptions",'),
        # SC14: Android's chooser-only date fields open the popup, never the chooser service Linux does not bind
        ("android_date_chooser", "InputMultipleFieldsUIEnabled() ||\n      lds::ApiPlatformIsAndroid()) {"),
    ],
)
def test_chain_c_review_fixes_stay_in_the_patches(feature, code):
    assert code in _added(patch_with(feature))


def test_the_barcode_decoder_is_the_pinned_zxing_cpp_release():
    """Patch 0061 builds zxing-cpp's readers from the archive build.sh pins: one version in build.sh, the generated
    Version.h and README.chromium, and a source list only of that archive's core/src and the patch's own files."""
    script = (NATIVE / "build.sh").read_text(encoding="utf-8")
    version = re.search(r"\nZXING_VERSION=(\d+\.\d+\.\d+)\n", script)[1]
    assert re.search(r"\nZXING_SHA256=[0-9a-f]{64}\n", script)
    assert 'echo "$ZXING_SHA256  $DL/zxing-cpp.tar.gz" | sha256sum -c -' in script
    files = DIFFS[patch_with("barcode_decoder")]
    assert f'#define ZXING_VERSION_STR "{version}"' in files["third_party/lds_zxing/Version.h"][1]
    assert f"Version: {version}" in files["third_party/lds_zxing/README.chromium"][1]
    build = "\n".join(files["third_party/lds_zxing/BUILD.gn"][1])
    sources = re.findall(r'^\s+"([^"]+\.(?:cc|cpp|c|h))",$', build, re.M)
    assert sources and all(f.startswith("src/core/src/") or f in ("Version.h", "lds_zxing.cc", "lds_zxing.h")
                           for f in sources)  # fmt: skip
    assert not [f for f in sources if re.search(r"Writer|Encoder|libzint|ZXingC\.cpp", f)]  # readers only


def test_the_hevc_encoder_is_the_pinned_kvazaar_release():
    """Patch 0196 builds kvazaar from the archive build.sh pins: one version in build.sh, version.h and
    README.chromium, its license named, and a source list only of that archive's src and the patch's own file."""
    script = (NATIVE / "build.sh").read_text(encoding="utf-8")
    version = re.search(r"\nKVAZAAR_VERSION=(\d+\.\d+\.\d+)\n", script)[1]
    assert re.search(r"\nKVAZAAR_SHA256=[0-9a-f]{64}\n", script)
    assert 'echo "$KVAZAAR_SHA256  $DL/kvazaar.tar.gz" | sha256sum -c -' in script
    files = DIFFS[patch_with("hevc_encoder")]
    assert f"#define KVZ_VERSION {version}" in files["third_party/lds_kvazaar/version.h"][1]
    assert f"Version: {version}" in files["third_party/lds_kvazaar/README.chromium"][1]
    assert "kvazaar (BSD-3-Clause)" in (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    build = "\n".join(files["third_party/lds_kvazaar/BUILD.gn"][1])
    sources = re.findall(r'"([^"]+\.c)"', build)
    assert sources and all(f.startswith("src/src/") or f == "lds_kvazaar.c" for f in sources)


READBACK = "lds-farbling-readback"  # the opt-in: getImageData noised too


def _get_image_data_code() -> dict[str, list[str]]:
    """{patch: lines it adds} for every patch that changes where Blink implements getImageData."""
    where = {"base_rendering_context_2d.cc", "image_data.cc"}
    return {name: added for name, files in DIFFS.items() for path, (_n, added) in files.items()
            if path.rsplit("/", 1)[-1] in where}  # fmt: skip


def test_get_image_data_stays_exact_without_the_readback_switch():
    """By default getImageData is exact, only exports change. The one patch that touches it is the
    readback opt-in, and what it adds there runs only when LdsFarblingReadbackKey() gives a key, which it does only
    with --lds-farbling-readback (on top of the seed's key)."""
    readback = patch_with("profile_noise_readback")
    code = _get_image_data_code()
    assert list(code) == [readback]
    added = "\n".join(code[readback])
    calls = re.findall(r"\bLds[A-Za-z]+\(", added)
    assert calls == ["LdsFarblingReadbackKey(", "LdsNoiseCovers(", "LdsNoiseReadback("], calls
    guard = re.search(
        r"if \(const std::optional<uint64_t> lds_key = LdsFarblingReadbackKey\(\);\n\s*lds_key && ", added
    )
    assert guard and added.index("LdsNoiseReadback(") > guard.end()  # inside the guarded block
    body = re.search(r"LdsFarblingReadbackKey\(\) \{\n(.*?)\n\}", _added(readback), re.S)
    assert body and f'HasSwitch("{READBACK}")' in body[1] and "? LdsFarblingKey() : std::nullopt" in body[1]
    assert READERS[READBACK] == {readback}


def test_get_image_data_is_noised_only_with_the_readback_switch():
    """With the switch: the 2D export rules (pixel rule then translucent rule, as toDataURL), decided over the whole
    canvas from a read with a 1-pixel margin, the read failing rather than going out exact; the switch is a flag the
    browser refuses without the seed, and the backend passes it only with noise profile and the build's feature."""
    readback = patch_with("profile_noise_readback")
    text = _added(readback)
    fn = re.search(r"bool LdsNoiseReadback\(.*?\n\}", text, re.S)
    assert fn and "LdsNoiseExportRows(LdsNoiseRule::k2D, key, pm, 0, h)" in fn[0]
    assert "makeOutset(1, 1)" in fn[0] and 'LdsNoiseExportFailed("getImageData")' in fn[0]
    assert 'ThrowRangeError("Out of memory at ImageData creation")' in "\n".join(_get_image_data_code()[readback])
    rows = [ln for chain, patch, ln in table_lines() if patch == readback and chain == "c"]
    assert any(f'.name = "{READBACK}", .problem = NoValue, .needs = "lds-farbling-seed"' in ln for ln in rows)
    emulation = (REPO / "backend/lds/runtime/browser/emulation.py").read_text(encoding="utf-8")
    assert re.search(
        r'"profile_noise" in features:\n\s+flags\.append\(f"--lds-farbling-seed=\{env\.noise_seed\}"\)\n'
        r'\s+if env\.noise_readback and "profile_noise_readback" in features:\n\s+flags\.append\("--lds-farbling-readback"\)',
        emulation,
    )


# ---- the series against pristine sources --------------------------------------------------------------------------


def _pristine() -> Path:
    """LDS_CHROMIUM_PRISTINE, or the copies of the official tarball's files beside build.sh's ~/chromium-build (a whole
    tree works too)."""
    options = [Path(p) for p in [os.environ.get("LDS_CHROMIUM_PRISTINE")] if p] or [
        Path.home() / f"chromium-build/pristine-tarball/chromium-{VERSION}",
        Path.home() / "chromium-build/pristine",
    ]
    reasons = []
    for root in options:
        if not root.is_dir():
            reasons.append(f"{root} absent or unreadable")
            continue
        created = {f for p in SERIES for f, (new, _) in DIFFS[p.name].items() if new}  # a later patch may change it
        needed = sorted({f for p in SERIES for f, (new, _) in DIFFS[p.name].items() if not new} - created)
        missing = [f for f in needed if not (root / f).is_file()]
        if not missing:
            return root
        reasons.append(f"{root} lacks {len(missing)} of the {len(needed)} files, e.g. {missing[0]}")
    pytest.skip("no pristine Chromium sources: " + "; ".join(reasons) + " (set LDS_CHROMIUM_PRISTINE)")


def test_the_series_applies_to_pristine_sources_without_fuzz_or_offset():
    """Each patch is tried with --dry-run --fuzz=0 on copies of the pristine files, then applied for the next one."""
    assert pt.check(_pristine()) == []


def test_profile_hooks_run_in_the_expected_order_on_the_patched_sources(tmp_path):
    """An offset or a repeated block can put a hook in the wrong method even when a regenerated diff applies."""
    pt._copy_touched(_pristine(), tmp_path, SERIES)
    pt.apply(tmp_path)

    def method(path, name):
        source = (tmp_path / path).read_text()
        return source.split(f"void {name}(", 1)[1].split("\n}", 1)[0]

    cached = method("services/device/geolocation/geolocation_context.cc", "GeolocationContext::QueryCachedPosition")
    assert cached.index("geoposition_override_->Clone()") < cached.index("LdsPosition()") < cached.index(
        "GeolocationProvider::GetInstance()->GetCachedPosition()"
    )
    assert "std::move(callback).Run(std::move(lds));\n    return;" in cached
    text = method("content/browser/renderer_host/render_widget_host_impl.cc", "RenderWidgetHostImpl::TextInputStateChanged")
    assert text.index("if (evicted)") < text.index("LdsSoftKeyboardFocusChanged(") < text.index(
        "saved_text_input_state_for_suppression_.reset()"
    )
    widget = "third_party/blink/renderer/core/frame/web_frame_widget_impl.cc"
    sizing = method(widget, "WebFrameWidgetImpl::ApplyVisualPropertiesSizing")
    assert sizing.index("GetOriginalScreenInfos().current().device_scale_factor") < sizing.index(
        "DeviceEmulator()->UpdateVisualProperties("
    )
    assert "DidUpdateSurfaceAndScreen(" not in sizing  # Blink already forwards the new effective screen
    update = method(widget, "WebFrameWidgetImpl::DidUpdateSurfaceAndScreen")
    assert "remote_frame->DidChangeScreenInfos(effective_screen_infos)" in update
    shutdown = method("third_party/blink/renderer/core/workers/worker_thread.cc",
                      "WorkerThread::PrepareForShutdownOnWorkerThread")
    assert shutdown.index("UnthrottleCurrentThread()") < shutdown.index("is_shutdown_deferred_")

    # Placeholder mode reports the address WebRTC asked for, not the TCP bind address.
    tcp = "services/network/p2p/socket_tcp.cc"
    init = method(tcp, "P2PSocketTcpBase::Init")
    before_connect, _ = init.split("socket_->Connect(", 1)
    assert (
        "if (LdsPlaceholderMode()) { if (local_address.address().empty()) { OnError(); return; } "
        "requested_local_address_ = local_address; }"
    ) in " ".join(before_connect.split())
    created = (tmp_path / tcp).read_text().split("bool P2PSocketTcpBase::DoSendSocketCreateMsg()", 1)[1].split("\n}", 1)[0]
    bound = created.split("socket_->GetLocalAddress(&local_address)", 1)[1]
    rewrite, _ = bound.split("client_->SocketCreated(local_address, remote_address)", 1)
    assert (
        "if (!requested_local_address_.address().empty()) "
        "{ local_address = requested_local_address_.CopyWithPort(local_address.port()); }"
    ) in " ".join(rewrite.split())
    # --lds-ipv4-only sends no AAAA, including localhost and an AAAA-only lookup.
    resolver = (tmp_path / "net/dns/host_resolver_manager.cc").read_text()
    local = resolver.split("HostResolverManager::ResolveLocally(", 1)[1].split("\n}", 1)[0]
    before_tasks, _ = local.split("CreateTaskSequence(job_key, cache_usage, secure_dns_policy, out_tasks)", 1)
    assert (
        "if (LdsIpv4Only() && job_key.query_types.size() == 1 && job_key.query_types.Has(DnsQueryType::AAAA)) "
        "{ return HostCache::Entry(ERR_NAME_NOT_RESOLVED, HostCache::Entry::SOURCE_UNKNOWN); }"
    ) in " ".join(before_tasks.split())
    localhost = resolver.split("HostResolverManager::ServeLocalhost(", 1)[1].split("\n}", 1)[0]
    assert "!LdsIpv4Only() && default_family_due_to_no_ipv6" in localhost
    hosts = resolver.split("HostResolverManager::ServeFromHosts(", 1)[1].split("\n}", 1)[0]
    assert "!LdsIpv4Only() && default_family_due_to_no_ipv6" in hosts
    host = method("services/network/p2p/socket_manager.cc", "P2PSocketManager::GetHostAddress")
    before_relay, _ = host.split("LdsRelayResolver::Start", 1)
    assert (
        "if (net::LdsIpv4Only() && address_family == net::ADDRESS_FAMILY_IPV6) "
        "{ std::move(callback).Run(net::IPAddressList()); return; }"
    ) in " ".join(before_relay.split())

    # A system lookup must keep AF_INET even when all the answers are loopback.
    system = method("net/dns/host_resolver_manager_job.cc", "HostResolverManager::Job::StartSystemTask")
    flags, create = system.split("HostResolverSystemTask::Create(", 1)
    assert (
        "HostResolverFlags flags = key_.flags; if (LdsIpv4Only()) "
        "{ flags &= ~HOST_RESOLVER_DEFAULT_FAMILY_SET_DUE_TO_NO_IPV6; }"
    ) in " ".join(flags.split())
    assert "DnsQueryTypeSetToAddressFamily(key_.query_types), flags, priority()" in " ".join(create.split())


def test_a_frame_rate_lds_sets_takes_the_synthetic_time_source():
    """Windows desktop session: --lds-max-fps=10 left requestAnimationFrame at 17.5 ms. Windows' DirectComposition
    vsync source and macOS' display link pace frames without DelayBasedTimeSource, so with --lds-max-fps or 0049's
    --lds-frame-rate the root frame sink takes the synthetic source on those platforms too."""
    diff = DIFFS[patch_with("max_fps")]
    source = "\n".join(diff["components/viz/common/frame_sinks/delay_based_time_source.cc"][1])
    assert "bool LdsFrameIntervalSet() {" in source and "LdsMinInterval(base::TimeDelta()).is_positive()" in source
    root = "\n".join(diff["components/viz/service/frame_sinks/root_compositor_frame_sink_impl.cc"][1])
    assert root.count("!LdsFrameIntervalSet()") == 2  # the Windows and the macOS vsync source


def test_a_desktop_window_is_placed_on_the_profiles_screen():
    """With --lds-screen pages see one screen at the origin, but screenX/screenY stayed this host's (a window
    on a second monitor was outside it). 0041 moves a desktop window, its page's view and the mouse's and wheel's
    screen position by one shift (from the host display's origin, kept inside the profile's screen); a phone keeps
    Blink's emulated window."""
    rwhi = "\n".join(DIFFS[patch_with("screen_single")]["content/browser/renderer_host/render_widget_host_impl.cc"][1])
    assert "gfx::Vector2d LdsScreenShift(RenderWidgetHostViewBase* view, const gfx::Rect& window)" in rwhi
    assert 'HasSwitch("lds-mobile")' in rwhi and "GetDisplayMatching(window).bounds().origin()" in rwhi
    assert "view_screen_rect.Offset(lds_shift);" in rwhi and "window_screen_rect.Offset(lds_shift);" in rwhi
    assert rwhi.count("LdsScreenShift(view_.get(), last_window_screen_rect_)") == 2  # the mouse and the wheel
    # the page's view and the mouse where the presented OS's frame has the page (--lds-view-offset), only below a
    # main frame's window and not in fullscreen
    assert patch_with("view_offset") == patch_with("screen_single")
    assert READERS["lds-view-offset"] == {patch_with("view_offset")}
    assert "host->owner_delegate()" in rwhi and "view_screen_rect.Offset(LdsViewOffset(view_.get()));" in rwhi
    assert rwhi.count("LdsViewOffset(view_.get())") == 3  # the view's rectangle, the mouse and the wheel


def test_han_falls_back_as_coretexts_cascade_on_a_mac_identity():
    """A Mac identity's Han took fontconfig's first face with it (Hiragino Sans GB, a 24 px line at 16 px
    where the device's is 22.5). 0099 takes the face CoreText's cascade names after the primary font (Songti SC after
    serif and script faces, PingFang SC else, .PingFang UI Text SC after the system font), each only under its own
    name, so the set's alias for PingFang (hvgl outlines: no LDS stack draws them) gives way to the face with its
    line box. With a Han locale (Chrome on macOS in zh-Hans, zh-Hant, ja, ko) CoreText takes that language's face
    after every family: PingFang SC, PingFang TC, Hiragino Kaku Gothic ProN, Apple SD Gothic Neo."""
    cache = "third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"
    code = "\n".join(DIFFS[patch_with("han_cascade")][cache][1])
    assert "GetLdsFontPlatform() == LdsFontPlatform::kMac" in code
    assert "uscript_getScript(c, &status) == USCRIPT_HAN" in code
    assert "LayoutLocale::LocaleForHan(font_description.Locale())" in code
    for script, faces in (("USCRIPT_SIMPLIFIED_HAN", "pingfang"), ("USCRIPT_TRADITIONAL_HAN", "pingfang_tc"),
                          ("USCRIPT_KATAKANA_OR_HIRAGANA", "japanese"), ("USCRIPT_HANGUL", "korean")):  # fmt: skip
        assert f"han_script == {script}" in code and f"base::span<const char* const>({faces})" in code
    assert '{"PingFang TC", "Songti TC"}' in code and '{"Hiragino Kaku Gothic ProN"}' in code
    assert '{"Apple SD Gothic Neo"}' in code
    assert all(f'"{f}"' in code for f in ("Times", "Georgia", "Apple Chancery", "Palatino", "Times New Roman"))
    assert '"Helvetica"' not in code and '"Menlo"' not in code  # their cascade takes PingFang SC
    assert '{"PingFang SC", "Songti SC"}' in code and '{".PingFang UI Text SC", "Heiti SC"}' in code
    # a face under its own name only, the primary font's too: the typeface's family name, English where it has one
    # (FontFamilyName() is the name table's first: SF's Catalan name took system-ui to PingFang's list, and CoreText's
    # PingFang SC, "蘋方-簡" there, never matched)
    assert "getFamilyName(&name);" in code and "const String primary = own_family(font_data_to_substitute);" in code
    assert "own_family(data) == family" in code


def test_other_scripts_fall_back_through_coretexts_cascade_list_on_a_mac_identity():
    """Chrome on macOS takes a character neither the page's
    families nor its standard font have from CTFontCreateForString of the primary font, the first face of that font's
    default cascade list with it; fontconfig's sort had no primary font (Hebrew Arial Hebrew after every family where
    CoreText takes Lucida Grande or Times New Roman; under a Chinese UI Cyrillic not Helvetica). 0111 walks macOS
    27.2's list of the primary's class (by name for Apple's families, else OS/2 sFamilyClass, monospace first), the
    primary skipped, each face under its own name, after 0099's Han and before fontconfig's fallback."""
    cache = "third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"
    header = "third_party/blink/public/common/lds_font_fallback.h"
    diff = DIFFS[patch_with("coretext_cascade")]
    code, lists = "\n".join(diff[cache][1]), "\n".join(diff[header][1])
    assert "GetLdsFontPlatform() == LdsFontPlatform::kMac" in code and "FontFallbackPriority::kText" in code
    assert "uscript_getScript(c, &status) != USCRIPT_HAN" in code and 'primary != "System Font"' in code
    assert "getTableData(SkSetFourByteTag('O', 'S', '/', '2'), 30, 1, &os2_class)" in code
    assert "SkSetFourByteTag('p', 'o', 's', 't'), 12, 4, post" in code and "primary, fixed_pitch, os2_class" in code
    assert "*visible == primary" in code and "isFixedPitch()" not in code.replace("say isFixedPitch()", "")
    assert "stand_in" not in code  # the set's PingFang alias is passed: its stand-ins have kana PingFang has not
    assert "own_family(data) == family && data->GlyphForCharacter(c)" in code
    # hidden entries: .Times Fallback is Times New Roman but for Arabic (CTFontCopyCharacterSet), the others in no set
    assert "lds::LdsCoreTextFace(entry, c)" in code and 'entry == ".Times Fallback"' in lists
    assert "(c >= 0x600 && c <= 0x6FF)" in lists and '"Courier", "Courier New", "Menlo", "Monaco"' in lists
    # 0099 before it (Han), 0102's Windows block and fontconfig after it
    whole = (NATIVE / "patches" / patch_with("coretext_cascade")).read_text()
    assert whole.index("patch 0111, --lds-font-platform=mac") < whole.index("patch 0102, --lds-font-platform=win")
    for head in ('"Helvetica", "Lucida Grande", ".Apple Symbols Fallback", "PingFang SC"',
                 '".Times Fallback", ".Apple Symbols Fallback", "Lucida Grande", "Geeza Pro"',
                 '"Apple Chancery", "Snell Roundhand", ".Apple Symbols Fallback"',
                 '"Zapfino", ".Apple Symbols Fallback", "Geeza Pro"', '"Menlo", "Monaco", ".Apple Symbols Fallback"'):
        assert head in lists, head
    assert "os2_family_class >= 1 && os2_family_class <= 7 ? LdsCoreTextClass::kSerif" in lists
    assert 'family == "Herculanum"' in lists and '"Times"};' in lists and '"Snell Roundhand"};' in lists
    assert "TEST(LdsFontFallbackTest, CoreTextCascade)" in "\n".join(diff["lds/font_fallback_unittest.cc"][1])


def test_the_cascades_apple_symbols_fallback_is_apple_symbols_and_zapf_dingbats():
    """The hidden .Apple Symbols Fallback, third in a sans face's cascade list, has 940 of Apple Symbols'
    characters and 170 of Zapf Dingbats' (CTFontCopyCharacterSet, macOS 27.2); Chrome 158 reports those faces for
    U+2611 and the Dingbats of a common emoji test, where 0111 went on down the list to Menlo or Hiragino Sans."""
    diff = DIFFS[patch_with("coretext_symbols")]
    lists = "\n".join(diff["third_party/blink/public/common/lds_font_fallback.h"][1])
    assert 'entry == ".Apple Symbols Fallback"' in lists and '"Zapf Dingbats"' in lists and '"Apple Symbols"' in lists
    assert "{0x2701, 0x2704}, {0x270C, 0x2727}" in lists and "{0x2610, 0x2612}" in lists
    assert 'LdsCoreTextFace(".Apple Symbols Fallback", 0x2611), "Apple Symbols"' in "\n".join(
        diff["lds/font_fallback_unittest.cc"][1])


def test_math_tanh_is_core_maths_with_the_cr_libm():
    """V8 158's Math.tanh is the C library's (std::tanh), the only Math function that is: a Mac identity
    on Linux showed glibc's tanh(0.123), one ulp below a Mac's. With --lds-libm=cr it is CORE-MATH's (the
    pinned commit's file, unchanged), Apple's for 99.7 % of doubles; glibc's without the switch; not on Windows."""
    diff = DIFFS[patch_with("libm_cr_tanh")]
    gn = "\n".join(diff["skia/BUILD.gn"][1])
    assert "core-math/tanh.c" in gn and "libm/lds_tanh.c" in gn
    shim = "\n".join(diff["third_party/skia/src/opts/lds_a64/libm/lds_tanh.c"][1])
    assert "if (lds_libm_cr()) {\n    return cr_tanh(x);" in shim and 'dlsym(RTLD_NEXT, "tanh")' in shim
    assert "#if !defined(_WIN32)" in shim and '__attribute__((visibility("hidden"))) double tanh(double x)' in shim
    assert 'extern "C" int lds_libm_cr() { return Cr(); }' in "\n".join(
        diff["third_party/skia/src/opts/lds_a64/SkLdsLibm.cpp"][1])
    assert "double cr_tanh(double x){" in "\n".join(
        diff["third_party/skia/src/opts/lds_a64/libm/core-math/tanh.c"][1])


def test_arm64_apple_takes_vdsps_sums_where_they_are_not_neons():
    """A Mac identity on x86 rendered the capture page's offline graph with NEON's Conv, Vsvesq and Zvmul;
    Chrome on an Apple Silicon Mac runs Accelerate's vDSP there (mac/vector_math_mac.h). 0116 models vDSP's order
    (Accelerate's on macOS 27.2) for --lds-audio-arch=arm64-apple only, Conv for DirectConvolver's 64
    taps, with a gtest of Accelerate's own bits; the Mac build keeps vDSP itself."""
    diff = DIFFS[patch_with("audio_vdsp_apple")]
    model = "\n".join(diff["third_party/blink/renderer/platform/audio/cpu/lds_a64/vector_math_vdsp.h"][1])
    assert "kSecondOrder = {0, 1, 2, 4, 5, 6, 7, 3}" in model and "kChain = {2, 0, 1, 2, 0, 1, 2, 0}" in model
    assert "std::fma(-imag1[i], imag2[i], real1[i] * real2[i])" in model
    assert "dest[i] = std::fma(source[i], scale, dest[i])" in model
    vm = "\n".join(diff["third_party/blink/renderer/platform/audio/vector_math.cc"][1])
    assert "if (LdsAudioApple() && filter.size() == vdsp::kConvTaps)" in vm
    for fn in ("Vsma", "Vsvesq", "Zvmul"):
        assert f"LDS_IMPL_VDSP({fn}," in vm
    assert "#define LDS_IMPL_VDSP(fn, ...) LDS_IMPL(fn, __VA_ARGS__)" in vm  # Mac and other builds: unchanged
    test = "\n".join(diff["lds/audio_vdsp_unittest.cc"][1])
    assert "0xa12be524afcf3c49ull" in test and "0x456800d3u" in test
    assert '"audio_vdsp_unittest.cc"' in "\n".join(diff["lds/tests_c.gni"][1])


def test_the_cr_libm_returns_macos_exp10f_log10f_exp2f_and_log2f():
    """The capture graph's DynamicsCompressor differed from a MacBook's at its first sample: Apple's
    __exp10f (clang's powf(10, x) on Darwin) and log10f are not correctly rounded (2043672 and 511 floats), CORE-MATH's
    are. 0118 runs double-precision kernels (tables, polynomial coefficients, FMAs fused) that return macOS 27.2's values
    for all 2^32 floats, under --lds-libm=cr; a powf of another base stays CORE-MATH's."""
    diff = DIFFS[patch_with("libm_apple")]
    model = "\n".join(diff["third_party/skia/src/opts/lds_a64/libm/lds_apple_libm.h"][1])
    assert '#include "lds_apple_libm_tables.h"' in model and "kExp2P1 = kExp10P1 * 128;" in model
    assert "inline float Exp10f(float x)" in model and "inline float Log2f(float x)" in model
    sk = "\n".join(diff["third_party/skia/src/opts/lds_a64/SkLdsLibm.cpp"][1])
    assert "return x == 10.0f ? lds_apple::Exp10f(y) : cr_powf(x, y);" in sk
    for line in ("LDS_LIBM1_CR(float, exp2f, lds_aor_exp2f, lds_apple::Exp2f)",
                 "LDS_LIBM1_CR(float, log10f, lds_bsd_log10f, lds_apple::Log10f)"):
        assert line in sk
    assert "0xc8dcacb6170d57cbull" in "\n".join(diff["lds/apple_libm_unittest.cc"][1])
    assert '{"powf", 0x41200000, 0xbbcfd36f, 0x3f7c49e2}' in "\n".join(diff["lds/p_libm_unittest.cc"][1])


def test_apples_libm_tables_are_computed_from_first_principles():
    """0118's tables and constants that follow from first principles are written by
    native/chromium/tools/apple_libm_tables.py (2^(i/128) rounded; 128 log2(10), log10(2); each log table's 1/c, the
    double within 2^16 ulps of 1/(1 + i/64) whose logarithm lies nearest a double, and that logarithm rounded): the
    patch's lds_apple_libm_tables.h is the script's output; only the polynomial coefficients are literals."""
    spec = importlib.util.spec_from_file_location("apple_libm_tables", NATIVE / "tools/apple_libm_tables.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)  # type: ignore[union-attr]
    diff = DIFFS[patch_with("libm_apple")]
    tables = "\n".join(diff["third_party/skia/src/opts/lds_a64/libm/lds_apple_libm_tables.h"][1]) + "\n"
    assert tables == gen.header()
    assert "kExp10Scale = 0x1.a934f0979a371p+8;" in tables and "{0x1.f81f81f81a3e5p-1, 0x1.b9476a50f6475p-8}," in tables
    model = "\n".join(diff["third_party/skia/src/opts/lds_a64/libm/lds_apple_libm.h"][1])
    coefficients = re.findall(r"-?0x1\.[0-9a-f]{13}p[-+]\d+", model)
    assert len(coefficients) == 10  # kExp10P0, kExp10P1, kLog10Poly, kLog2Poly


def test_coretexts_fallback_face_follows_its_weight_traits():
    """Chrome on macOS falls back to Hiragino Sans W3 at weight 400, the face CoreText's weight trait (the
    private 'appl' record of Apple's fonts) calls regular; fontconfig's OS/2 classes took W4. 0120 picks the cascade's
    face at the primary's weight, then the family's face CoreText matches to the text's weight (Blink's
    ToCTFontWeight), by its PostScript name; CoreText's bold trait decides synthetic bold too. An emoji the cascade
    takes from Apple Color Emoji is Chrome's monochrome face (italic ✈: Menlo Regular, as Menlo Italic lacks it)."""
    diff = DIFFS[patch_with("coretext_weights")]
    header = "\n".join(diff["third_party/blink/public/common/lds_font_fallback.h"][1])
    assert '{"Hiragino Sans", "HiraginoSans-W3", 0.0f},' in header
    assert '{"Hiragino Sans", "HiraginoSans-W4", 0.23f},' in header and '{"Impact", 0.62f}' in header
    cache = "\n".join(diff["third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"][1])
    assert "AlternateFontName::kLocalUniqueFace" in cache and cache.count("LdsCoreTextFallbackFace(") == 4
    # an emoji CoreText takes from Apple Color Emoji: the monochrome face through Apple Color Emoji's list
    assert 'if (family == "Apple Color Emoji" && unicode::IsEmoji(c)) {' in cache and "/*regular_entry=*/true" in cache
    skia = "\n".join(diff["third_party/blink/renderer/platform/fonts/skia/font_cache_skia.cc"][1])
    assert "!lds_coretext_bold(*typeface)" in skia
    assert "TEST(LdsFontFallbackTest, CoreTextWeights)" in "\n".join(diff["lds/font_fallback_unittest.cc"][1])


def test_an_emoji_beyond_256_px_is_measured_at_skias_canonical_64_px():
    """SVGRect: a MacBook lays a 200 px SVG emoji out at 400.3996 px (scale(1.000999), a 2x screen);
    beyond 256 px Skia measures at 64 px and scales (SkStrikeSpec::MakeCanonicalized), so Chrome on macOS has a linear
    advance and the 64 px box scaled, where 0033 rounded CoreText's advance at every size. 0121 follows Skia."""
    diff = DIFFS[patch_with("coretext_emoji_large")]
    hb = "\n".join(diff["third_party/blink/renderer/platform/fonts/shaping/harfbuzz_face.cc"][1])
    assert "if (LdsSkiaCanonicalSize(data.font_)) {" in hb and "64 * (size / 64)" in hb
    stm = "\n".join(diff["third_party/blink/renderer/platform/fonts/skia/skia_text_metrics.cc"][1])
    assert "skew_x * skew_x + size * size > kMaxSizeSquared" in stm
    assert "*bounds = LdsMacEmojiBoundsAnySize(font, glyph);" in stm


def test_apple_color_emoji_is_a_colour_font_and_pingfang_is_coretexts_on_a_mac():
    """On a Mac host fontconfig's Fontations scanner looked for "SBIX", so Apple Color Emoji (sbix) was no colour
    font and a Mac identity's emoji fell to Noto Color Emoji wherever the library had it (0100, every OS). PingFang's
    hvgl outlines (macOS 26) were no outlines to it, nor drawn by Fontations: on macOS they count, and a face whose
    outlines only CoreText reads is CoreText's typeface of its PostScript name at its variation (mac-0100)."""
    mod = "third_party/fontconfig/src/fc-fontations/mod.rs"
    assert '["COLR", "SVG ", "CBLC", "sbix"]' in "\n".join(DIFFS[patch_with("fontconfig_sbix_color")][mod][1])
    mac = next(p.name for p in LAYERS if "coretext_hvgl" in p.features)
    files = LAYER_DIFFS[mac]
    assert 'cfg!(target_os = "macos") && has_one_of_tables(font, ["hvgl"])' in "\n".join(files[mod][1])
    fdm = "\n".join(files["content/child/font_data/font_data_manager.cc"][1])
    assert "has('h', 'v', 'g', 'l') || has('g', 'l', 'y', 'f')" in fdm and "CTFontCreateWithName" in fdm
    assert "CFStringCompare(found.get(), name.get(), 0) != kCFCompareEqualTo" in fdm  # not CoreText's stand-in
    assert "setVariationDesignPosition" in fdm and "SkMakeTypefaceFromCTFont" in fdm
    fci = "\n".join(files["third_party/blink/renderer/platform/fonts/skia/sktypeface_factory.cc"][1])
    assert "fci->makeTypeface(font_identity, skia::DefaultFontMgr())" in fci  # fallback by id: the same manager


def test_fontconfigs_sort_orders_equal_scores_as_glibc_on_every_c_library():
    """A Mac identity on Windows drew an Arabic letter after system-ui in Times New Roman
    (Linux, Mac host: Arial), and in a Chinese UI Hebrew, Arabic, Thai, Hangul and Devanagari after system-ui in each
    script's font (Linux: Arial Unicode MS), same set, files and scanner. The fonts tie in every score of
    gfx::GetFallbackFontForChar's FcFontSort (Arial, Times New Roman and Tahoma are all 5.01; after the language
    pass every font but the first of each language scores 10000), and the order of ties was the C library's qsort:
    glibc's is stable, Windows' and macOS' are not. 0112 breaks ties by the place before each sort, as glibc keeps
    them (lds_unittests EqualScoresKeepTheStableSortsOrder on Linux and macOS)."""
    diff = DIFFS[patch_with("fontconfig_stable_sort")]
    fcmatch = "\n".join(diff["third_party/fontconfig/src/src/fcmatch.c"][1])
    assert "return a->order < b->order ? -1 : a->order > b->order;" in fcmatch
    assert "newp->order = newp - nodes;" in fcmatch and "nodeps[f]->order = f;" in fcmatch
    test = "\n".join(diff["lds/p_font_matching_unittest.cc"][1])
    assert "TEST(LdsFontMatching, EqualScoresKeepTheStableSortsOrder)" in test
    assert '(Order{"B", "C1", "C2", "C3", "C4", "A1", "A2", "A3", "A4"})' in test


# ---- automation stealth: an opt-in (patch 0063) --------------------------------------------------------------------


def test_automation_stealth_changes_the_inspector_only_with_its_switch():
    """The V8 inspector asks its client (Blink: the switch, read once) at every place it would run page code to
    describe or preview a value; without --lds-automation-stealth the client answers false and every path is stock.
    The backend passes the switch only for automation.stealth with the channel, on a build with the feature."""
    stealth = patch_with("automation_stealth")
    files = DIFFS[stealth]
    assert READERS["lds-automation-stealth"] == {stealth}
    blink = "\n".join(files["third_party/blink/renderer/core/inspector/thread_debugger_common_impl.cc"][1])
    assert 'HasSwitch(\n      "lds-automation-stealth")' in blink and "static const bool on" in blink
    assert "virtual bool ldsAutomationStealth() { return false; }" in "\n".join(files["v8/include/v8-inspector.h"][1])
    mirror = "\n".join(files["v8/src/inspector/value-mirror.cc"][1])
    # each changed path: the error's name, message and stack, a built-in getter in previews, a collection's length
    assert "if (ldsStealth(context)) return ldsDataProperty(context, object, name);" in mirror
    assert "!stack.has_value() && ldsStealth(context)" in mirror and "!ldsStealth(context) &&" in mirror
    assert "ldsStealth(context) ? ldsDataProperty(context, value, length)" in mirror
    table = "\n".join(files["v8/src/inspector/v8-console-message.cc"][1])  # console.table's columns
    assert "!inspector->client()->ldsAutomationStealth()" in table
    manager = (REPO / "backend/lds/runtime/browser/manager.py").read_text(encoding="utf-8")
    assert re.search(r'if stealth and "automation_stealth" not in native:\n\s+raise LdsError\("automation_stealth_unsup',
                     manager)  # fmt: skip
    assert re.search(r'if stealth:\n\s+args\.append\("--lds-automation-stealth"\)', manager)


def test_coretexts_hidden_faces_are_drawn_in_fallback_and_never_found_by_a_page():
    """0122: after the system font and after a cascade list without the character Chrome on macOS draws
    CoreText's hidden faces (macOS 27.2's tables of every code point); no page
    finds a family or local() name beginning with a dot (font_cache_mac.mm IsSystemFontName), queryLocalFonts lists
    none: refused before the platform data cache, LDS's own lookups allowed. Device Lab's list is the tables' hidden
    faces less .Apple Color Emoji UI, plus Safari's .CJK Symbols Fallback TC (WebKit 0085), whose table is the same."""
    from lds.devicelab.resolve import MAC_HIDDEN_FACES

    diff = DIFFS[patch_with("coretext_hidden")]
    cache = "\n".join(diff["third_party/blink/renderer/platform/fonts/font_platform_data_cache.cc"][1])
    assert "creation_params.Family()[0] == '.'" in cache and "LdsCoreTextRefusesHidden()" in cache
    linux = "\n".join(diff["third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"][1])
    assert "base::AutoReset<bool> hidden_faces(&LdsCoreTextHiddenLookup(), true)" in linux
    assert "/*system=*/true" in linux and "/*system=*/false" in linux
    listing = "\n".join(diff["content/browser/font_access/font_enumeration_data_source_linux.cc"][1])
    assert "family[0] == '.'" in listing
    tables = "\n".join(diff["third_party/blink/public/common/lds_coretext_fallback_tables.h"][1])
    faces = re.findall(r'\{"([^"]*)", "([^"]*)"\}', tables)
    ranges = [tuple(int(v, 16) if i < 2 else int(v) for i, v in enumerate(r))
              for r in re.findall(r"\{0x([0-9A-F]+), 0x([0-9A-F]+), (\d+)\}", tables)]  # fmt: skip
    assert ranges and all(a <= b for a, b, _f in ranges) and all(f < len(faces) for _a, _b, f in ranges)
    hidden = {f for f, _ps in faces if f.startswith(".") and f != ".PingFang"}
    assert set(MAC_HIDDEN_FACES) == hidden - {".Apple Color Emoji UI"} | {".CJK Symbols Fallback TC"}
    webkit = pt.parse((REPO / "native/webkit/patches/0085-lds-coretext-hidden.patch").read_text(encoding="utf-8"))
    wk = webkit["Source/WebCore/platform/graphics/skia/LDSCoreTextFallback.h"][1]
    chromium = diff["third_party/blink/public/common/lds_coretext_fallback_tables.h"][1]
    assert [ln.replace("WebCore::LDSCoreText", "blink::lds") for ln in wk] == chromium


def test_a_mac_identitys_optical_size_is_the_specified_size_not_the_zoomed_one():
    """0123: Blink here zooms the font size by the device scale factor, Chrome on a Mac does not; 0064's opsz
    from the zoomed size drew SF's Display design in the DOM at a Mac's 2x (16px system-ui 110.24 px, the Mac 124.8125).
    The optical size is AdjustedSpecifiedSize, as for web fonts; the cache key stays the Mac's (no specified size)."""
    diff = DIFFS[patch_with("coretext_optical_size_css")]
    code = "\n".join(diff["third_party/blink/renderer/platform/fonts/skia/font_cache_skia.cc"][1])
    assert "font_description.AdjustedSpecifiedSize());" in code
    assert list(diff) == ["third_party/blink/renderer/platform/fonts/skia/font_cache_skia.cc"]


def test_a_mac_identitys_system_fallback_and_variable_advances_are_coretexts():
    """0124: after the system font Chrome on macOS makes a face per request at the text's specified size
    (a canvas's 24px Arabic after a page's 12px at 2x: .SF Arabic at opsz 24, 43.47442626953125, here opsz 12), so the
    lookup is keyed by that size (a variation tag no font has, never applied); a variable font without 'trak' gets
    CoreText's advances, hmtx plus the HVAR delta unrounded at 16.16-truncated coordinates (20 px 36.324554443359375,
    Fontations' rounded delta 36.328125), not for a font with 'avar'; the model's gtest has Chrome 158's widths."""
    diff = DIFFS[patch_with("coretext_variable_advances")]
    assert patch_with("coretext_fallback_optical_size") == patch_with("coretext_variable_advances")
    linux = "\n".join(diff["third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"][1])
    assert "SkSetFourByteTag('l', 'd', 's', 'S')" in linux and "description.AdjustedSpecifiedSize()" in linux
    assert "*this, keyed, *font_data_to_substitute, c, /*system=*/true)" in linux
    face = "\n".join(diff["third_party/blink/renderer/platform/fonts/shaping/harfbuzz_face.cc"][1])
    assert "SkSetFourByteTag('a', 'v', 'a', 'r')" in face and "LdsCoreTextVariableAdvance(*hb_font_data" in face
    model = "\n".join(diff["third_party/blink/public/common/lds_coretext_advances.h"][1])
    assert "return (fixed + 2) >> 2;" in model and "static_cast<float>((advance + delta) * size / upem)" in model
    test = "\n".join(diff["lds/coretext_advances_unittest.cc"][1])
    assert "{20, 400, 36.324554443359375}" in test and "-11915" in test
    assert "coretext_advances_unittest.cc" in "\n".join(diff["lds/tests_c.gni"][1])


def test_a_mac_identitys_advances_are_coretexts_for_static_avar_and_gvar_faces_and_hidden_faces_get_their_opsz():
    """0125, CTFontGetAdvancesForGlyphs on macOS 27.2: a static face's advance is units * (size / upem),
    a float, truncated to 16.16 (HarfBuzz's sub-font scale truncated Noto Sans Armenian's 831 units at 12 px to 653524,
    Chrome 653525: the five -apple-system cells of section 12.15); an 'avar' map applies to the 16.16 coordinate before
    its 2.14 step; a gvar-only face (.ThonburiUI) keeps whole units as a 16.16 fraction of the em; HarfBuzz's own
    advances only for 'trak', as on the Mac. A collection's face keeps its index when its opsz is set (Fontations gave
    the face itself back: .CJK Symbols Fallback SC at opsz 20, Chrome's 19), and system-ui gets the CSS weight."""
    diff = DIFFS[patch_with("coretext_static_advances")]
    features = ("coretext_avar_advances", "coretext_gvar_advances", "coretext_collection_optical_size",
                "coretext_system_weight")  # fmt: skip
    assert all(patch_with(f) == patch_with("coretext_static_advances") for f in features)
    model = "\n".join(diff["third_party/blink/public/common/lds_coretext_advances.h"][1])
    assert "static_cast<float>(units * (static_cast<double>(size) / upem))" in model
    assert "CoreTextCoordinate214(static_cast<int32_t>(mapped * 65536))" in model
    assert "static_cast<int64_t>(static_cast<double>(units) / upem * 65536) / 65536.0 * upem" in model
    face = "\n".join(diff["third_party/blink/renderer/platform/fonts/shaping/harfbuzz_face.cc"][1])
    assert "return !has_sbix && has_trak;" in face and "has_fvar" not in face
    assert "hb_font_set_var_coords_normalized(model.gvar_font.get()" in face
    assert "return model;  // patch 0125: a static face, hmtx alone" in face
    skia = "\n".join(diff["third_party/blink/renderer/platform/fonts/skia/font_cache_skia.cc"][1])
    assert "args.setCollectionIndex(collection_index);" in skia and 'family.equals("System Font")' in skia
    test = "\n".join(diff["lds/coretext_advances_unittest.cc"][1])
    assert "653525" in test and "2297" in test and "17.089691162109375" in test


def test_a_mac_identitys_han_a_language_face_lacks_falls_back_as_without_the_language():
    """0132: Chrome on macOS asks CoreText without a language, so Han the content language's face lacks
    takes the language-free list (after system-ui .PingFang UI SC); a language's stand-in only where its family is not
    in the set; ja's and ko's serif standard fonts cascade to Songti SC."""
    diff = DIFFS[patch_with("coretext_han_language")]
    linux = "\n".join(diff["third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"][1])
    assert "from(families, families.data() != neutral.data())" in linux and "from(neutral, false)" in linux
    assert "if (language && own && own_family(own) == family)" in linux
    assert '"AppleMyungjo", "Hiragino Mincho ProN"};' in linux


def test_a_mac_identitys_pingfang_regions_and_size_band_follow_chrome_on_macos():
    """0133: what .PingFang UI SC lacks after the system font in TC's face, else HK's (PingFang TC,
    then HK after another font); 28 px is the small band only at its own optical size; below 18 px the fallback
    family's Regular is CoreText's cascade face (※ and ƀ in Helvetica Neue at 100 to 500, as Chrome 158)."""
    diff = DIFFS[patch_with("coretext_pingfang_regions")]
    assert patch_with("coretext_device_band") == patch_with("coretext_pingfang_regions")
    linux = "\n".join(diff["third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"][1])
    assert "for (std::string_view region : lds::kLdsPingFangUIRegions)" in linux
    assert '{"PingFang SC", "PingFang TC", "PingFang HK", "Songti SC"}' in linux
    assert "LdsCoreTextFallbackFace(cache, description, family, primary, c, false, 0.0f)" in linux
    assert "regular.SetWeight(kNormalWeightValue);" in linux
    header = "\n".join(diff["third_party/blink/public/common/lds_font_fallback.h"][1])
    assert 'kLdsPingFangUIRegions[] = {"SC", "TC", "HK"}' in header
    assert "return size >= 18 && !(size == 28 && (specified < 0 || specified == 28));" in header


def test_a_mac_identitys_fallback_follows_weight_size_and_bold_as_chrome_on_macos():
    """0129: after the system font the walk at the text's weight and size band (lds_coretext_weight_tables.h,
    sorted, valid faces, both bands), Han in .PingFang UI SC's face by its PostScript name (lds::LdsPingFangUIFace), a
    fallback face emboldened after a bold primary (font_cache_mac.mm's rule), an OpenType variable face's bold trait by
    its wght; the resolver adds .PingFang UI SC to a Mac Chrome identity's set only with coretext_pingfang_ui."""
    from lds.devicelab.resolve import MAC_PINGFANG_UI

    diff = DIFFS[patch_with("coretext_pingfang_ui")]
    linux = "\n".join(diff["third_party/blink/renderer/platform/fonts/linux/font_cache_linux.cc"][1])
    assert "lds::LdsCoreTextSystemFace(" in linux and "lds::LdsPingFangUIFace(" in linux
    assert 'own_family(data) == ".PingFang UI SC"' in linux and "emboldened.SetSyntheticBold(true);" in linux
    assert "LdsEmboldenedAfter(" in linux and "LdsHvglWeightTrait(typeface)" in linux
    skia = "\n".join(diff["third_party/blink/renderer/platform/fonts/skia/font_cache_skia.cc"][1])
    assert "face.getTableSize(SkSetFourByteTag('S', 'T', 'A', 'T'))" in skia
    header = "\n".join(diff["third_party/blink/public/common/lds_font_fallback.h"][1])
    assert "inline std::string LdsPingFangUIFace(int css_weight, float size)" in header
    assert "return size >= 18 && size != 28;" in header
    table = "\n".join(diff["third_party/blink/public/common/lds_coretext_weight_tables.h"][1])
    faces = re.findall(r'\{"([^"]*)", "([^"]*)"\}', table)
    rows = [(int(w), b == "true", int(x, 16), int(y, 16), int(f))
            for w, b, x, y, f in re.findall(r"\{(\d+), (true|false), 0x([0-9A-F]+), 0x([0-9A-F]+), (\d+)\}", table)]  # fmt: skip
    assert rows == sorted(rows) and all(a <= b and f < len(faces) for _w, _l, a, b, f in rows)
    assert {large for _w, large, *_ in rows} == {False, True} and (300, True, 0x2639, 0x263B) in {r[:4] for r in rows}
    assert MAC_PINGFANG_UI == ".PingFang UI SC"
    matching = "\n".join(diff["third_party/skia/src/ports/SkFontConfigInterface_direct.cpp"][1])
    assert "SkLds::StretchFirst() && matchFamily" in matching and "FcFontList(fc, want.get(), objects)" in matching
    main = "\n".join(diff["chrome/app/chrome_main_delegate.cc"][1])
    assert 'if (platform == "mac") {' in main and "SkLds::SetStretchFirst(true);" in main

