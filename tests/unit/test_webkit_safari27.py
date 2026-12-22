"""Safari 27 sessions use the captured WebKit generation and the device's CPU answers."""

import base64
import gzip
import json

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values


def device(doc, **values):
    return engines.webkit_device(docs_of(with_values(doc, **values)))


@pytest.mark.parametrize(
    "family,version,crios",
    [
        ("macos", "27.2", False),
        ("ios", "27.2", False),
        ("ipados", "27.2", False),
        ("macos", "27.3", False),
        ("ios", "27.2", True),
        ("ios", "18.7", False),
    ],
)
def test_device_names_select_independent_switches(family, version, crios):
    mac = family == "macos"
    modern = version == "27.3"
    window = ["Array", "ApplePayError", "AuthenticatorResponse", "RemotePlayback", "WebTransport"]
    if mac:
        window += ["Notification", "PushManager", "MediaSessionCoordinator"]
    if family != "ios":
        window += ["MediaSource", "SourceBuffer"]
    if modern:
        window += ["DisposableStack", "CloseWatcher", "Temporal", "QuotaExceededError", "IDBRecord"]
    else:
        window += ["SVGPathSeg"]
    styles = (
        ["user-select", "corner-bottom-right-shape", "object-view-box", "hyphenate-limit-lines"]
        if modern
        else ["-webkit-hyphenate-limit-lines"]
    )
    if modern or not mac:
        styles += ["-webkit-tap-highlight-color"]
    keys = {
        "window": window,
        "html_element": ["autocorrect"] + (["headingReset"] if modern else []) + ([] if mac else ["autocapitalize"]),
        "navigator": ["userAgent"] + (["globalPrivacyControl"] if modern else []),
        "document": ["title"] + (["ariaNotify"] if crios else []),
        "computed_style": styles,
    }
    d = device(
        safari_doc() if mac else iphone_doc(),
        **{
            "platform.os_family": family,
            "platform.os_version": version,
            "browser.family": "chrome" if crios else "safari",
            "browser.version": "155.0" if crios else version,
            "capabilities.global_keys": keys,
            "cpu.nan_sign": 127,
        },
    )
    have = {"safari27", "media_source_managed"}
    env = webkit.device_env(d, have)
    _, prefs = webkit.device_switches(d, have)
    assert env.get("LDS_SAFARI_27") == ("mac" if modern else None)
    assert env.get("JSC_ldsSafari27") == ("true" if modern else None)
    assert env["JSC_ldsArmRelaxedSIMD"] == "true"  # ARM's NaN in WebAssembly, whatever the release
    assert env.get("LDS_MEDIA_SOURCE") == ("managed" if family == "ios" else None)
    signed = env["LDS_SAFARI_KEYS"].split(",")
    for key, enabled in {
        "SVG": not modern,
        "Quota": modern,
        "PayError": True,
        "Auth": True,
        "UserSelect": modern,
        "Lines": modern,
        "Autocorrect": True,
        "Capitalize": not mac,
    }.items():
        assert ("+" if enabled else "-") + "Native" + key in signed
    for name in (
        "ExplicitResourceManagement",
        "CloseWatcher",
        "Temporal",
        "IndexedDBGetAllRecordsAndGetAllOptions",
        "LdsGPC",
        "CSSCornerShape",
        "CSSObjectViewBox",
        "HeadingOffset",
    ):
        assert prefs[name] is modern
    assert prefs["RemotePlayback"] is True
    assert prefs["MediaSessionCoordinator"] is prefs["PushAPI"] is prefs["Notifications"] is mac
    assert prefs["MediaSource"] is (family != "ios")
    assert prefs["LdsTapHighlight"] is (modern or not mac)
    assert prefs["IsARIANotify"] is crios
    assert prefs["ModelElement"] is False
    assert not any(k.startswith("Native") for k in prefs)
    assert "LDS_SAFARI_KEYS" not in webkit.device_env(d, set())


@pytest.mark.parametrize(
    "version,modern", [("18.7", False), ("27", False), ("27.2", False), ("27.3", True), ("28.0", True)]
)
@pytest.mark.parametrize("crios", [False, True])
def test_user_agent_fallback_without_key_lists(version, modern, crios):
    ua = f"Mozilla/5.0 Version/{version} Safari/605.1.15"
    if crios:
        ua = f"Mozilla/5.0 (iPhone; CPU iPhone OS {version.replace('.', '_')} like Mac OS X) CriOS/155.0"
    d = device(
        iphone_doc() if crios else safari_doc(),
        **{
            "browser.version": "155.0" if crios else "",
            "browser.family": "chrome" if crios else "safari",
            "platform.os_version": "",
            "platform.user_agent": ua,
        },
    )
    for have in (set(), {"safari27"}):
        env = webkit.device_env(d, have)
        _, prefs = webkit.device_switches(d, have)
        enabled = bool(have and modern)
        assert env.get("LDS_SAFARI_27") == (("ios" if crios else "mac") if enabled else None)
        assert env.get("JSC_ldsIteratorZip") == (str(modern).lower() if have else None)
        for name in ("WasmMemory64", "TrackConfiguration", "LdsDuplex"):  # new in 27.3
            assert prefs.get(name) is (modern if have else None)
        for name in ("InputTypeColorEnhancements", "SwitchControl", "AltitudeAngle"):  # an iPhone's 27.2 has them
            assert prefs.get(name) is (True if have and (modern or version == "27.2") else None)
        assert prefs.get("ExplicitResourceManagement") is (modern if have else None)
        assert prefs.get("RemotePlayback") is (True if have and (modern or version == "27.2") else None)
        assert "IsARIANotify" not in prefs
        assert bool(prefs.get("ModelElement")) is bool(have and (modern or (crios and version == "27.2")))


@pytest.mark.parametrize("gzip_packed", [False, True])
def test_interface_members_override_release_defaults_and_global_lists_take_priority(gzip_packed):
    table = {
        "globalThis": ["", "Array() HTMLModelElement() DisposableStack() QuotaExceededError()", ""],
        "Navigator": ["", "", "globalPrivacyControl:"],
        "Document": ["", "", "ariaNotify()"],
        "Request": ["", "", "url:"],
        "HTMLInputElement": ["", "", "colorSpace= checked="],
        "Iterator": ["", "from()", "chunks() join()"],
        "CSSStyleProperties": ["", "", "user-select= hyphenate-limit-lines="],
    }
    text = json.dumps(table)
    packed = {"gzip": base64.b64encode(gzip.compress(text.encode())).decode()} if gzip_packed else {"text": text}
    d = device(
        safari_doc(),
        **{
            "browser.version": "27.2",
            "browser.interfaces": packed,
            "capabilities.global_keys": {
                "navigator": ["userAgent"],
                "computed_style": ["-webkit-hyphenate-limit-lines"],
            },
        },
    )
    env = webkit.device_env(d, {"safari27"})
    _, prefs = webkit.device_switches(d, {"safari27"})
    assert env["LDS_SAFARI_27"] == "mac"
    assert env["JSC_ldsIteratorZip"] == "false"
    assert "-NativeLines," in env["LDS_SAFARI_KEYS"] and "-NativeUserSelect," in env["LDS_SAFARI_KEYS"]
    assert prefs["IsARIANotify"] and prefs["ModelElement"]
    assert prefs["IteratorChunking"] and prefs["IteratorJoin"] and not prefs["IteratorIncludes"]
    assert not prefs["LdsGPC"] and not prefs["LdsDuplex"]
    assert prefs["InputTypeColorEnhancements"] and not prefs["SwitchControl"]


def test_interface_only_switches_do_not_shift_the_release():
    table = {
        "Iterator": ["", "from() zipKeyed()", "join()"],
        "Symbol": ["", "dispose", ""],
        "SVGPathElement": ["", "", "animatedPathSegList:"],
        "MediaMetadata": ["", "", "trackIdentifier="],
        "HTMLMediaElement": ["", "", "remote:"],
        "Request": ["", "", "duplex:"],
    }
    d = device(safari_doc(), **{"browser.version": "18.7", "browser.interfaces": {"text": json.dumps(table)}})
    _, prefs = webkit.device_switches(d, {"safari27"})
    assert prefs["ExplicitResourceManagement"] and prefs["IteratorJoin"] and prefs["LdsDuplex"]
    assert prefs["RemotePlayback"] and prefs["MediaSessionPlaylist"] and not prefs["LdsGPC"]
    env = webkit.device_env(d, {"safari27"})
    assert env["JSC_ldsIteratorZip"] == "true" and "+NativeSVG," in env["LDS_SAFARI_KEYS"]
    assert "LDS_SAFARI_27" not in env
    _, legacy = webkit.device_switches(d, set())
    assert "LdsDuplex" not in legacy and "ExplicitResourceManagement" not in legacy


def test_partial_interfaces_or_invalid_packing_dont_disable_unmeasured_names():
    for table in ({"Request": ["", "", "url:"]}, {"gzip": "?"}, {"gzip": "H4sI"}):
        d = device(safari_doc(), **{"browser.version": "27.3", "browser.interfaces": table})
        _, prefs = webkit.device_switches(d, {"safari27"})
        assert prefs["ExplicitResourceManagement"]
        assert prefs["LdsDuplex"] is ("Request" not in table)


def test_capture_precedes_ua_and_independent_keys_can_select_an_older_surface():
    ua = "Mozilla/5.0 Version/27.3 Safari/605.1.15"
    doc = safari_doc(**{"browser.version": "27.2", "platform.user_agent": ua})
    assert "safari27" not in device(doc)
    for enabled in (True, False):
        keys = {
            "window": ["SVGPathSeg"] + (["HTMLModelElement"] if enabled else []),
            "document": ["title"] + (["ariaNotify"] if enabled else []),
            "navigator": ["globalPrivacyControl"],
        }
        d = device(doc, **{"capabilities.global_keys": keys})
        _, prefs = webkit.device_switches(d, {"safari27"})
        assert prefs["IsARIANotify"] is prefs["ModelElement"] is enabled
        assert prefs["LdsGPC"] and not prefs["ExplicitResourceManagement"]
        assert "LDS_SAFARI_27" not in webkit.device_env(d, {"safari27"})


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


def wasm(memory64, multi, relaxed, types):
    memory = ["buffer", "constructor", "grow", *(["type"] if types else [])]
    return {
        "features": {"memory64": memory64, "multi_memory": multi, "relaxed_simd": relaxed, "simd": True},
        "names": {"WebAssembly.Memory.prototype": memory},
    }


@pytest.mark.parametrize("version,modern", [("27.2", False), ("27.3", True)])
def test_webassembly_follows_the_release_and_then_the_capture(version, modern):
    want = {"WasmMemory64": modern, "WasmMultiMemory": modern, "WasmRelaxedSIMD": modern, "WasmJSTypes": not modern}
    _, prefs = webkit.device_switches(device(safari_doc(), **{"browser.version": version}), {"safari27"})
    assert {k: prefs[k] for k in want} == want
    captured = {"browser.version": version, "cpu.wasm_features": wasm(not modern, modern, not modern, modern)}
    _, prefs = webkit.device_switches(device(safari_doc(), **captured), {"safari27"})
    assert prefs["WasmMemory64"] is prefs["WasmRelaxedSIMD"] is (not modern)
    assert prefs["WasmMultiMemory"] is prefs["WasmJSTypes"] is modern
    assert engines.wasm_preferences({"features": {"memory64": None}, "names": {}}) == {}


@pytest.mark.parametrize("version,release", [("26.3", None), ("27.2", "27.2"), ("27.3", "27")])
def test_safari_272_runtime_and_reference_time(version, release):
    have = {"safari27", "safari272", "safari_platform", "safari_rtc", "math_library", "math_library_apple"}
    doc = safari_doc(**{"browser.version": version, "cpu.nan_sign": 127})
    env = webkit.device_env(device(doc), have)
    assert env.get("JSC_ldsSafari") == ("true" if release else None)
    assert env["LDS_SAFARI_RTC"] == (release or "27")
    assert env["JSC_ldsMathLibrary"] == "apple"
    # the captured offer decides before the release does; a prefix without the patches keeps what it has
    for lines, answer in ((["a=rtcp-fb:111 rrtr"], "27.2"), (["a=rtpmap:111 opus/48000/2"], "27")):
        d = device(doc, **{"capabilities.rtc_offer": {"sdp": lines}})
        assert webkit.device_env(d, have)["LDS_SAFARI_RTC"] == (answer if release else "27.2" if answer == "27.2" else "27")
    # the launch keeps the device's profile version
    session = webkit.engine_env({"platform": "iPhone"}, device=device(doc), features=have)
    assert session["LDS_SAFARI_RTC"] == env["LDS_SAFARI_RTC"]
    old = webkit.device_env(device(doc), {"safari27", "safari_platform", "safari_rtc", "math_library"})
    assert "JSC_ldsSafari" not in old and old["LDS_SAFARI_RTC"] == "27" and old["JSC_ldsMathLibrary"] == "cr"


@pytest.mark.parametrize("platform,modern", [("mac", True), ("ios", False)])
def test_safari_interfaces_follow_release_until_measured(platform, modern):
    d = {"safari27" if modern else "safari272": platform}
    selected = webkit._safari_features(d)
    assert selected["AzimuthAngle"] and selected["CanvasColorSpace"]
    assert selected["NativePaySetup"] and selected["NativeDigital"]
    assert selected["NotificationEvent"] is (platform == "mac")
    assert selected["NativeBrowserReadonly"] is True
    assert selected["NativeTouchGeometry"] is selected["NativeTouchGesture"] is (platform == "ios")
    assert selected["NativeFitTolerance"] and selected["NativeOldFontTech"] is (not modern)
    assert selected["LdsHyphenateChars"] is selected["NativeHighlights"] is selected["CSSIfFunction"] is modern
    for key in ("NativeGPUError", "NativeGPUView", "NativeSubgroups", "NativePrecommit", "NativeTransition"):
        assert selected[key] is modern

    d = device(
        safari_doc(),
        **{
            "browser.version": "27.3",
            "browser.interfaces": {
                "GPUTexture": ["", "", "format:"],
                "GPUAdapterInfo": ["", "", "vendor:"],
                "PointerEvent": ["", "", "altitudeAngle:"],
                "ServiceWorkerRegistration": ["", "", "scope:"],
            },
        },
    )
    selected = webkit._safari_features(d)
    assert not selected["NativeGPUView"] and not selected["NativeSubgroups"]
    assert selected["AltitudeAngle"] and not selected["AzimuthAngle"] and not selected["NotificationEvent"]


def test_media_workers_need_thread_safe_backend(monkeypatch):
    d = {"safari272": "ios"}
    have = {"safari27", "media_source_workers"}
    monkeypatch.setattr(webkit.sys, "platform", "linux")
    assert "media_source_workers" not in webkit.device_switches(d, have)[0]
    d["key_features"] = {"EnvironmentMediaWorker": True}
    assert "media_source_workers" not in webkit.device_switches(d, have)[0]
    monkeypatch.setattr(webkit.sys, "platform", "darwin")
    assert "media_source_workers" in webkit.device_switches(d, have)[0]
    assert "media_source_workers" not in webkit.device_switches(d, {"safari27"})[0]
    d["key_features"] = {"EnvironmentMediaWorker": False}
    assert "media_source_workers" not in webkit.device_switches(d, have)[0]


def test_legacy_media_follows_measured_window():
    have = {"safari27", "legacy_encrypted_media"}
    for names in [["Array"], ["Array", "WebKitMediaKeys"]]:
        d = device(safari_doc(), **{"browser.version": "27.2", "capabilities.global_keys": {"window": names}})
        assert ("legacy_encrypted_media" in webkit.device_switches(d, have)[0]) is ("WebKitMediaKeys" in names)


@pytest.mark.skipif(webkit.sys.platform != "linux", reason="GTK transport")
def test_webtransport_versions_and_inventory():
    have = {"safari27", "safari_transport"}
    for key in ("safari272", "safari27"):
        d = {key: "ios"}
        assert webkit.device_switches(d, have)[1]["WebTransport"]
        assert not webkit.device_switches(d, {"safari27"})[1]["WebTransport"]
        env = webkit.device_env(d, have)["LDS_SAFARI_KEYS"].split(",")
        assert "+NativeTransportTimeout" in env
        for member in ("TransportWriter", "ResponseHeaders", "TransportExport", "BufferedDatagrams", "TransportOverride"):
            assert ("+" if key == "safari27" else "-") + "Native" + member in env
        d["key_features"] = {"WebTransport": False, "NativeTransportWriter": False}
        assert not webkit.device_switches(d, have)[1]["WebTransport"]
        assert "-NativeTransportWriter," in webkit.device_env(d, have)["LDS_SAFARI_KEYS"]


def test_image_decoder_follows_version_and_window_inventory():
    for version, names, expected in [
        ("26.0", None, False),
        ("27.2", None, False),
        ("27.3", None, True),
        ("27.2", ["Array", "ImageDecoder"], True),
        ("27.3", ["Array", "ImageBitmap"], False),
    ]:
        d = device(
            safari_doc(),
            **{"browser.version": version, "capabilities.global_keys": {"window": names} if names else {}},
        )
        env = webkit.device_env(d, {"safari27"})
        assert ("+NativeImageDecoder," in env.get("LDS_SAFARI_KEYS", "")) is expected


def test_browser_descriptor_and_worker_static_override_release():
    for token, readonly in [("browser", True), ("browser:", True), ("browser=", False)]:
        d = device(
            iphone_doc(),
            **{
                "browser.version": "27.2",
                "browser.interfaces": {"globalThis": ["", "Array() " + token, ""]},
            },
        )
        assert webkit._safari_features(d)["NativeBrowserReadonly"] is readonly
        assert webkit._safari_features(d)["NativeBrowserGetter"] is (token == "browser:")
    d = device(
        safari_doc(),
        **{"browser.version": "27.3", "browser.interfaces": {"MediaSource": ["EventTarget", "isTypeSupported()", ""]}},
    )
    assert not webkit._safari_features(d)["EnvironmentMediaWorker"]
    assert webkit.device_env({"safari27": "mac"}, {"safari27"})["LDS_TOUCH_EVENTS"] == "none"
    assert webkit.device_env({"safari272": "ios"}, {"safari27"})["LDS_TOUCH_EVENTS"] == "touch"
