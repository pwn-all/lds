"""Safari 27 sessions use the captured WebKit generation and the device's CPU answers."""

import base64
import json

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values


def device(doc, **values):
    return engines.webkit_device(docs_of(with_values(doc, **values)))


@pytest.mark.parametrize(
    "family,version,expected",
    [("macos", "26.4", None), ("macos", "27.3", "mac"), ("ios", "27", "ios"), ("ipados", "27.1", "ios")],
)
def test_generation_and_build_both_gate_the_safari_preferences(family, version, expected):
    d = device(safari_doc(), **{"browser.version": version, "platform.os_family": family})
    assert d.get("safari27") == expected
    for features in (set(), {"safari27"}):
        enabled = bool(features and expected)
        env = webkit.device_env(d, features)
        _, prefs = webkit.device_switches(d, features)
        assert env.get("LDS_SAFARI_27") == (expected if enabled else None)
        assert env.get("JSC_ldsSafari27") == ("true" if enabled else None)
        assert ("JSC_ldsArmRelaxedSIMD" in env) == enabled
        for name in (
            "WasmMemory64",
            "ExplicitResourceManagement",
            "InputTypeColorEnhancements",
            "RemotePlayback",
            "LdsSafari27",
        ):
            assert prefs.get(name) is (True if enabled else None)
        assert prefs.get("CSSFontVariantEmoji") is (False if enabled else None)
        assert prefs.get("MediaSessionCoordinator") is (True if enabled and expected == "mac" else None)


def test_safari_version_has_priority_over_user_agent_and_reduced_ios_versions_use_the_captured_globals():
    ua = "Mozilla/5.0 Version/27.3 Safari/605.1.15"
    for version, expected in (("", "mac"), ("26.0", None)):
        assert (
            device(safari_doc(), **{"browser.version": version, "platform.user_agent": ua}).get("safari27") == expected
        )
    chrome = iphone_doc(**{"browser.family": "chrome", "browser.version": "155.0", "platform.os_version": ""})
    for major, names, expected in ((18, [], None), (18, ["DisposableStack"], "ios"), (26, [], None), (27, [], "ios")):
        d = device(
            chrome,
            **{
                "platform.user_agent": f"Mozilla/5.0 (iPhone; CPU iPhone OS {major}_0 like Mac OS X) CriOS/155.0",
                "capabilities.global_keys": {"window": names},
            },
        )
        assert d.get("safari27") == expected


@pytest.mark.parametrize("bits,arm", [("7fc00000", True), ("ffc00000", False)])
def test_cpu_answer_selects_the_relaxed_simd_variant(bits, arm):
    d = device(
        safari_doc(),
        **{"browser.version": "27.3", "cpu.nan_sign": 255 if arm else 127, "cpu.instruction_set": {"nan": [bits] * 4}},
    )
    env = webkit.device_env(d, {"safari27", "nan_canonical"})
    assert env.get("JSC_ldsArmRelaxedSIMD") == ("true" if arm else None)
    assert env.get("JSC_ldsCanonicalNaNStores") == ("1" if arm else None)


def test_webauthn_extensions_are_a_separate_observation_including_an_explicit_empty_list():
    doc = with_values(
        safari_doc(),
        **{
            "browser.version": "27.3",
            "capabilities.webauthn": {"uvpaa": True, "conditional": False, "capabilities": {"hybridTransport": False}},
        },
    )
    for quirks, expected in (
        ({}, ["largeBlob", "prf"]),
        ({"webauthn_extensions": []}, []),
        ({"webauthn_extensions": ["extension:prf", "other", 42]}, ["prf"]),
    ):
        env = webkit.device_env(device(doc, **{"capabilities.quirks": quirks}), {"safari27"})
        answers = json.loads(base64.b64decode(env["LDS_WEBAUTHN"]))
        assert answers["capabilities"] == {"hybridTransport": False, **{f"extension:{key}": True for key in expected}}
        assert answers["hybrid"] is answers["conditional"] is False
    assert device(doc, **{"browser.version": "26.0"})["webauthn"]["capabilities"] == {"hybridTransport": False}
