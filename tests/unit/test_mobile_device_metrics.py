"""Patch 0012's mobile renderer settings against Chromium 159's Android defaults.

Android 159 ships InputMultipleFieldsUIWithPointerChecks as stable, which also turns InputMultipleFieldsUI on
and skips the date rules in android.css. A mobile profile must keep that default. Overlay scrollbars stay on
for --lds-mobile so a cross-process frame does not take a classic gutter.
"""

import importlib.util
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
NATIVE = REPO / "native/chromium"
PATCH_0012 = (NATIVE / "patches/0012-lds-device-metrics.patch").read_text(encoding="utf-8")
PATCH_0017 = (NATIVE / "patches/0017-lds-unittests.patch").read_text(encoding="utf-8")

_spec = importlib.util.spec_from_file_location("patchtool", NATIVE / "patchtool.py")
assert _spec and _spec.loader
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)


def _pristine() -> Path:
    options = [Path(p) for p in [os.environ.get("LDS_CHROMIUM_PRISTINE")] if p] or [
        Path("/root/Projects/LDS/chromium-build/c/chromium-159.0.8154.112"),
        Path.home() / "chromium-build/pristine-tarball/chromium-159.0.8154.112",
    ]
    for root in options:
        if (root / "third_party/blink/renderer/platform/runtime_enabled_features.json5").is_file():
            return root
    pytest.skip("no pristine Chromium 159 sources")


def test_android_159_enables_the_pointer_check_date_ui() -> None:
    src = _pristine()
    table = pt.blink_features(src)
    assert "InputMultipleFieldsUIWithPointerChecks" in table["Android"]
    assert "InputMultipleFieldsUIWithPointerChecks" in table["Linux"]
    assert "InputMultipleFieldsUI" not in table["Android"]
    assert "InputMultipleFieldsUI" in table["Linux"]
    json5 = (src / "third_party/blink/renderer/platform/runtime_enabled_features.json5").read_text(encoding="utf-8")
    block = json5.split('name: "InputMultipleFieldsUI"', 1)[1].split("name:", 1)[0]
    assert 'implied_by: ["InputMultipleFieldsUIWithPointerChecks"]' in block
    android_css = (src / "third_party/blink/renderer/core/html/resources/android.css").read_text(encoding="utf-8")
    assert "@supports not blink-feature(InputMultipleFieldsUIWithPointerChecks)" in android_css


def test_mobile_switch_keeps_the_159_date_feature_and_overlay_scrollbars() -> None:
    assert 'set_feature("MobileLayoutTheme", true);' in PATCH_0012
    assert 'set_feature("OrientationEvent", true);' in PATCH_0012
    assert "set_overlay_scrollbars(true);" in PATCH_0012
    assert "InputMultipleFieldsUIWithPointerChecks" not in PATCH_0012
    overlay = PATCH_0012.split("bool ShouldUseOverlayScrollbar", 1)[1]
    assert 'HasSwitch("lds-mobile")' in overlay
    assert "InitializedForCurrentProcess()" in overlay
    # The disable of the implying feature must not come back in the unit test either.
    assert 'features.contains("InputMultipleFieldsUIWithPointerChecks")' in PATCH_0017
    assert '{"InputMultipleFieldsUIWithPointerChecks", false}' not in PATCH_0017


def test_mobile_overrides_run_after_blink_feature_switches() -> None:
    runtime = PATCH_0012.split("+++ b/content/child/runtime_features.cc", 1)[1].split("\n--- ", 1)[0]
    assert runtime.index("lds-webrtc-off") < runtime.index("ApplyLdsMobileFeatures") < runtime.index(
        "kXSLTEnabledPolicy"
    )
    src = (_pristine() / "content/child/runtime_features.cc").read_text(encoding="utf-8")
    body = src.split("void SetRuntimeFeaturesDefaultsAndUpdateFromArgs", 1)[1]
    assert body.index("kDisableBlinkFeatures") < body.index("kXSLTEnabledPolicy") < body.index(
        "ResolveInvalidConfigurations()"
    )
