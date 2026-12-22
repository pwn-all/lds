"""The web API set of the platform a profile presents and what those APIs answer without a person (patch
0040): build.sh's table, the launch switches, the validator's rows and the Device Lab plan and report, on
synthetic tables and snapshots. The real browser proves them in tests/integration/test_native_api_platform.py."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lds.devicelab.report import build_report
from lds.devicelab.resolve import NO_API_TABLE, NOT_CAPTURED_SC, PLATFORM_APIS, HostInfo, resolve
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import NATIVE, PATCHED, UNSUPPORTED, Context, validate
from tests.unit.test_device_accuracy import FEATURES, profile, rows_of, snap

REPO = Path(__file__).resolve().parents[2]
PATCHTOOL = REPO / "native/chromium/patchtool.py"

# A table as build.sh writes it (the real one of Chromium 157 is larger: patchtool.blink_features of the tree)
TABLE = {
    "Android": ["ContactsManager", "ContactsManagerExtraProperties", "DigitalGoods", "DisplayCutoutAPI",
                "NetInfoDownlinkMax", "OrientationEvent", "PagePopupless", "WebBluetooth", "WebNFC"],
    "ChromeOS": ["DigitalGoods", "EyeDropperAPI", "FontAccess", "WebBluetooth", "WebHID"],
    "Linux": ["EyeDropperAPI", "FontAccess", "NotificationConstructor", "PagePopup", "WebHID"],
    "Mac": ["BarcodeDetector", "EyeDropperAPI", "FontAccess", "PagePopup", "WebBluetooth", "WebHID"],
    "Win": ["EyeDropperAPI", "FontAccess", "PagePopup", "WebBluetooth", "WebHID"],
}  # fmt: skip
ANDROID = {
    "user_agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile "
    "Safari/537.36",
    "client_hints": {"platform": "Android", "platform_version": "17.0.0", "mobile": True},
    "mobile": True,
}
MAC_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari"
)


def env(**values: Any) -> BrowserEnvironmentConfig:
    return BrowserEnvironmentConfig.model_validate(values)


# ---- build.sh: lds-build.json "blink_features" --------------------------------------------------------------------


def test_the_table_lists_per_platform_the_features_stable_there_whose_status_differs(tmp_path: Path) -> None:
    """Read with the tree's own json5 parser (a stand-in here); a feature stable everywhere is on every list, one stable nowhere on none."""
    parser = tmp_path / "third_party/pyjson5/src/json5"
    parser.mkdir(parents=True)
    (parser / "__init__.py").write_text("import json\nloads = json.loads\n")
    features = [
        {"name": "Everywhere", "status": "stable"},
        {"name": "Nowhere", "status": "experimental"},
        {"name": "NotAndroid", "status": {"Android": "", "default": "stable"}},
        {"name": "AndroidOnly", "status": {"Android": "stable", "default": "test"}},
        {"name": "MacWin", "status": {"Mac": "stable", "Win": "stable"}},
        {"name": "NoStatus"},
    ]
    src = tmp_path / "third_party/blink/renderer/platform/runtime_enabled_features.json5"
    src.parent.mkdir(parents=True)
    src.write_text(json.dumps({"parameters": {}, "data": features}))
    before = sys.modules.get("json5"), sys.path.copy()
    # Run the build command in its own interpreter so the stand-in never shadows Chromium's parser.
    output = subprocess.check_output([sys.executable, PATCHTOOL, "blink-features", tmp_path])
    assert json.loads(output) == {
        "Android": ["AndroidOnly", "Everywhere"],
        "ChromeOS": ["Everywhere", "NotAndroid"],
        "Linux": ["Everywhere", "NotAndroid"],
        "Mac": ["Everywhere", "MacWin", "NotAndroid"],
        "Win": ["Everywhere", "MacWin", "NotAndroid"],
    }
    assert (sys.modules.get("json5"), sys.path) == before


def _pristine(path: str) -> str:
    """A pristine Chromium source file (as tests/unit/test_native_patches.py finds them), or skip."""
    version = (REPO / "native/chromium/VERSION").read_text().split("CHROMIUM_VERSION=")[1].split()[0]
    for root in [
        os.environ.get("LDS_CHROMIUM_PRISTINE"),
        f"{Path.home()}/chromium-build/pristine-tarball/chromium-{version}",
    ]:
        if root and (Path(root) / path).is_file():
            return (Path(root) / path).read_text()
    pytest.skip(f"no pristine {path} (set LDS_CHROMIUM_PRISTINE)")


def test_the_embedder_and_android_version_rules_are_chromiums() -> None:
    """EMBEDDER_FEATURES and ANDROID_BELOW repeat code outside the json5 table; a new Chromium must still have it."""
    client = _pristine("chrome/renderer/chrome_content_renderer_client.cc")
    web_share = (
        r"#if BUILDFLAG\(IS_ANDROID\) \|\| BUILDFLAG\(IS_CHROMEOS\) \|\| BUILDFLAG\(IS_WIN\) \|\| \\\n"
        r"\s+BUILDFLAG\(IS_MAC\)\n\s+blink::WebRuntimeFeatures::EnableWebShare\(true\);"
    )
    assert re.search(web_share, client)
    assert emulation.EMBEDDER_FEATURES == {"WebShare": ("Android", "ChromeOS", "Mac", "Win")}
    runtime = _pristine("content/child/runtime_features.cc")
    rules = {
        "P": ["DisplayCutoutAPI"],
        "CINNAMON_BUN": ["EyeDropperAPI"],
        "U": ["UnsafeEscapingUnboundedElementOnTheOpenWeb", "UnsafeUnboundedElementOnTheOpenWeb", "UnboundedElement"],
    }
    for sdk, features in rules.items():
        block = runtime.split(f"SDK_VERSION_{sdk}) {{", 1)[1].split("}", 1)[0]
        assert re.findall(r"Enable(\w+)\(false\)", block) == features
    below = {
        "DisplayCutoutAPI": 9,
        "EyeDropperAPI": 17,
        "UnboundedElement": 14,
        "UnsafeUnboundedElementOnTheOpenWeb": 14,
        "UnsafeEscapingUnboundedElementOnTheOpenWeb": 14,
    }
    assert below == emulation.ANDROID_BELOW  # Android 9 is SDK P (28), Android 14 SDK U (34)


def test_build_sh_writes_the_table_into_the_manifest() -> None:
    script = (REPO / "native/chromium/build.sh").read_text()
    assert 'BLINK=$(python3 "$HERE/patchtool.py" blink-features "$SRC")' in script
    assert '"blink_features": $BLINK' in script


# ---- the launch: stock --enable/--disable-blink-features and --lds-api-platform ------------------------------------


def test_an_android_profile_gets_androids_api_set_and_its_answers() -> None:
    info = {"features": ["api_platform"], "blink_features": TABLE}
    flags = emulation.platform_flags(env(**ANDROID), info)
    assert flags == [
        "--enable-blink-features=ContactsManager,ContactsManagerExtraProperties,DigitalGoods,DisplayCutoutAPI,"
        "NetInfoDownlinkMax,OrientationEvent,WebBluetooth,WebNFC,WebShare",  # WebShare: the embedder's (chrome/)
        "--disable-blink-features=EyeDropperAPI,FontAccess,NotificationConstructor,WebHID",
        "--lds-api-platform=android",
    ]  # PagePopup and the unknown PagePopupless: not API_FEATURES, left as on Linux


def test_android_date_fields_are_chooser_only_with_patch_0062() -> None:
    """Android's date and time fields (InputMultipleFieldsUI off) only where patch 0062 opens a chooser for them;
    without it, and on other platforms, they stay Linux's."""
    feats = frozenset({"api_platform", "android_date_chooser"})
    _, disable = emulation.blink_features(env(**ANDROID), TABLE, feats)
    assert "InputMultipleFieldsUI" in disable
    _, without = emulation.blink_features(env(**ANDROID), TABLE, frozenset({"api_platform"}))
    assert "InputMultipleFieldsUI" not in without
    mac = env(user_agent=MAC_UA, client_hints={"platform": "macOS"})
    assert "InputMultipleFieldsUI" not in emulation.blink_features(mac, TABLE, feats)[1]
    assert emulation.api_set(env(**ANDROID), TABLE, feats) == emulation.api_set(
        env(**ANDROID), TABLE, frozenset({"api_platform"}))  # not an API: the API set is the same  # fmt: skip


def test_a_devices_own_state_turns_an_api_on_or_off() -> None:
    feats = frozenset({"api_platform"})
    enable, disable = emulation.blink_features(
        env(**ANDROID, api_features={"WebHID": False, "DocumentPictureInPictureAPI": True, "PagePopup": False}),
        {**TABLE, "Android": [*TABLE["Android"], "WebHID"]}, feats)  # fmt: skip
    assert "WebHID" in disable and "DocumentPictureInPictureAPI" in enable
    assert "PagePopup" not in disable  # not an API_FEATURES one: never switched


def test_without_patch_0040_the_services_linux_lacks_stay_off() -> None:
    """Web Share, Digital Goods and NFC have no service on Linux: their first call would end the renderer (NFC once
    DevTools grants "nfc")."""
    enable, _ = emulation.blink_features(env(**ANDROID), TABLE, frozenset())
    assert not {"WebShare", "DigitalGoods", "WebNFC"} & set(enable) and "WebBluetooth" in enable
    assert not any(f.startswith("--lds-api-platform") for f in emulation.platform_flags(env(**ANDROID), {
        "features": [], "blink_features": TABLE}))  # fmt: skip


@pytest.mark.parametrize(
    ("version", "off"),
    [
        ("8.1.0", {"DisplayCutoutAPI", "UnboundedElement", "EyeDropperAPI"}),
        ("13.0.0", {"UnboundedElement", "EyeDropperAPI"}),
        ("14.0.0", {"EyeDropperAPI"}),
        ("16.0.0", {"EyeDropperAPI"}),
        ("", {"EyeDropperAPI"}),
    ],
)
def test_an_older_android_version_turns_off_what_content_turns_off_there(version: str, off: set[str]) -> None:
    """content/child/runtime_features.cc: DisplayCutoutAPI below Android 9 (SDK P), UnboundedElement below 14 (U)."""
    hints = {**ANDROID["client_hints"], "platform_version": version}
    enable, disable = emulation.blink_features(env(**{**ANDROID, "client_hints": hints}), TABLE, frozenset())
    assert {f for f in emulation.ANDROID_BELOW if f in disable} == off | (
        {"UnsafeUnboundedElementOnTheOpenWeb", "UnsafeEscapingUnboundedElementOnTheOpenWeb"}
        if "UnboundedElement" in off
        else set()
    )
    assert not off & set(enable)


def test_desktop_platforms_and_linux() -> None:
    mac = env(user_agent=MAC_UA, client_hints={"platform": "macOS"})
    assert emulation.platform_flags(mac, {"features": ["api_platform"], "blink_features": TABLE}) == [
        "--enable-blink-features=BarcodeDetector,WebBluetooth,WebShare",
        "--disable-blink-features=NotificationConstructor",
        "--lds-api-platform=mac",
    ]
    linux = env(user_agent="Mozilla/5.0 (X11; Linux x86_64) Chrome/157.0.0.0 Safari/537.36")
    assert emulation.platform_flags(linux, {"features": ["api_platform"], "blink_features": TABLE}) == []
    assert emulation.platform_flags(env(**ANDROID), {"features": ["api_platform"]}) == [
        "--lds-api-platform=android"
    ]  # an older manifest: no table, nothing to switch; the answers still follow the platform


def test_a_windows_build_switches_from_its_own_set() -> None:
    """lds-build.json "platform": "windows": the build's own set is Win's (Web Share by the embedder), so a Linux
    profile turns Win's extras off, a Windows one switches nothing but keeps the answers, a Mac one starts from Win."""
    info = {"features": ["api_platform"], "blink_features": TABLE, "platform": "windows"}
    assert emulation.build_api_key(info) == "Win" and emulation.build_api_key({"features": []}) == "Linux"
    linux = env(user_agent="Mozilla/5.0 (X11; Linux x86_64) Chrome/157.0.0.0 Safari/537.36")
    assert emulation.platform_flags(linux, info) == [
        "--enable-blink-features=NotificationConstructor",
        "--disable-blink-features=WebBluetooth,WebShare",
    ]
    win = env(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/157.0.0.0 Safari/537.36")
    assert emulation.platform_flags(win, info) == ["--lds-api-platform=win"]
    mac = env(user_agent=MAC_UA, client_hints={"platform": "macOS"})
    assert emulation.platform_flags(mac, info) == ["--enable-blink-features=BarcodeDetector", "--lds-api-platform=mac"]
    assert emulation.api_set(linux, TABLE, frozenset(["api_platform"]), "Win") == emulation.api_set(
        linux, TABLE, frozenset(["api_platform"])
    )  # the same set from either build


def test_a_linux_devices_own_set_on_either_build() -> None:
    """A device presenting Linux with its own API state (Device Lab: an Android tablet's Chrome in desktop mode): the
    same set from a Linux and a Windows build, without the services no --lds-api-platform answers there (Digital
    Goods' call waited forever on Windows, ended the renderer on Linux)."""
    own = {"ContactsManager": True, "DigitalGoods": True, "WebNFC": True, "WebShare": True}
    linux = env(user_agent="Mozilla/5.0 (X11; Linux x86_64) Chrome/157.0.0.0 Safari/537.36", api_features=own)
    features = frozenset(["api_platform"])
    assert emulation.api_set(linux, TABLE, features) == emulation.api_set(linux, TABLE, features, "Win")
    assert "ContactsManager" in emulation.api_set(linux, TABLE, features)
    assert not emulation.api_set(linux, TABLE, features, "Win") & {"DigitalGoods", "WebNFC", "WebShare"}
    info = {"features": ["api_platform"], "blink_features": TABLE, "platform": "windows"}
    assert not any(f.startswith("--lds-api-platform") for f in emulation.platform_flags(linux, info))


# ---- the validator --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("build", "api", "answers", "code"),
    [
        ({"features": [*FEATURES, "api_platform"], "blink_features": TABLE}, PATCHED, PATCHED, None),
        ({"features": FEATURES, "blink_features": TABLE}, NATIVE, UNSUPPORTED, "api_platform_partial"),
        ({"features": [*FEATURES, "api_platform"]}, UNSUPPORTED, PATCHED, "api_platform_unsupported"),
    ],
)
def test_the_validator_states_the_mechanism_and_accuracy(build, api, answers, code) -> None:
    rep = validate(env(**ANDROID), Context("chromium", "process", "157.0.8103.78", build))
    assert (rep.params["api_platform"], rep.params["api_answers"]) == (api, answers)
    assert rep.accuracy.get("api_platform") == ("class" if api != UNSUPPORTED else None)
    assert rep.accuracy.get("api_answers") == ("plausible" if answers != UNSUPPORTED else None)
    codes = {i["code"] for i in rep.issues}
    assert (code in codes) if code else not codes & {"api_platform_partial", "api_platform_unsupported"}


def test_a_linux_profile_has_the_builds_own_set() -> None:
    rep = validate(env(), Context("chromium", "process", "157.0.8103.78", {"features": FEATURES}))
    assert (rep.params["api_platform"], rep.params["api_answers"]) == (NATIVE, NATIVE)


# ---- Device Lab: the plan against the snapshot, the report against the session ------------------------------------

ANSWERS = {
    "bluetooth.availability": True,
    "contacts.properties": ["email", "name", "tel", "address", "icon"],
    "digital_goods": "OperationError: unsupported context",
    "permission.nfc": "prompt",
    "permission.keyboard-lock": "TypeError",
    "permission.pointer-lock": "TypeError",
    "permission.local-fonts": "TypeError",
}


def android(**apis: bool) -> Any:
    """The Android fixture captured with collector 1.2.0: its apis plus the platform keys, and the answers."""
    base = snap("android_chrome").value("capabilities", "apis")
    return snap(
        "android_chrome",
        platform__os_version="17.0.0",
        capabilities__apis={**base, **apis},
        capabilities__answers=ANSWERS,
    )


def lab_host(*extra: str, table: Any = TABLE) -> HostInfo:
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": [*FEATURES, *extra],
             "blink_features": table}  # fmt: skip
    return HostInfo("linux", build, True, {"DejaVu Sans", "Roboto", "Noto Serif"})


def test_the_plan_requests_the_devices_own_set() -> None:
    """Each API the device was captured with, as it had it (its browser's field trials and build differ from the json5
    statuses: Chrome 157 on a Pixel had Document PiP and no WebHID); the rest of the set is the platform's."""
    doc = android(web_share=True, contacts=True, web_nfc=True, digital_goods=True, local_font_access=False, hid=False,
                  bluetooth=True, eye_dropper=True, document_pip=True)  # fmt: skip
    r = resolve(profile(), {"s1": doc}, lab_host("api_platform"))
    apis, answers = rows_of(r)["capabilities.apis.platform"], rows_of(r)["capabilities.answers"]
    assert (apis.plan, apis.mechanism, apis.accuracy) == ("APPLY", PATCHED, "class")
    assert apis.requested == apis.source and set(apis.source) <= set(PLATFORM_APIS)
    assert "differs" not in apis.reason
    assert r.env is not None
    own = r.env.api_features or {}
    assert {"EyeDropperAPI": True, "DocumentPictureInPictureAPI": True, "WebHID": False}.items() <= own.items()
    without = rows_of(resolve(profile(), {"s1": doc}, lab_host()))["capabilities.apis.platform"]
    assert without.requested["web_share"] is False  # no service on Linux without patch 0040
    assert without.reason.endswith("the device differs in digital_goods, web_nfc, web_share (this build cannot give "
                                   "it the device's)")  # fmt: skip
    assert (answers.plan, answers.mechanism, answers.accuracy, answers.requested) == (
        "APPLY", PATCHED, "plausible", ANSWERS)  # fmt: skip
    assert "differs" not in answers.reason


def test_a_session_with_the_requested_set_is_applied_and_one_without_is_a_mismatch() -> None:
    doc = android(web_share=True, contacts=True, web_nfc=True, local_font_access=False, hid=False, bluetooth=True)
    r = resolve(profile(), {"s1": doc}, lab_host("api_platform"))
    assert r.env is not None
    session = android(web_share=True, contacts=True, web_nfc=True, local_font_access=False, hid=False, bluetooth=True)
    out = {x["parameter"]: x for x in build_report(r.rows, session, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["capabilities.apis.platform"]["result"] == "APPLIED"
    assert out["capabilities.answers"]["result"] == "APPLIED"
    linux = android(web_share=False, contacts=False, web_nfc=False, local_font_access=True, hid=True, bluetooth=False)
    linux = snap("android_chrome", capabilities__apis=linux.value("capabilities", "apis"),
                 capabilities__answers={**ANSWERS, "permission.local-fonts": "prompt"})  # fmt: skip
    out = {x["parameter"]: x for x in build_report(r.rows, linux, r.env, "157.0.8103.78", None, None)["rows"]}
    assert out["capabilities.apis.platform"]["result"] == "MISMATCH"
    assert out["capabilities.answers"]["observed"]["permission.local-fonts"] == "valid"  # validity, not state
    assert out["capabilities.answers"]["result"] == "MISMATCH"


def test_field_trial_apis_follow_the_devices_keys() -> None:
    """navigator.globalPrivacyControl, document.browsingTopics and window.XSLTProcessor (Chrome 157
    has it, Chrome 158 has it off by default): the same in every json5 status, Chrome turns them by field trial; the
    capture's global keys decide, by the stock switches."""
    keys = {"window": ["XSLTProcessor"], "navigator": ["userAgent", "globalPrivacyControl"], "document": ["title"]}
    doc = snap("android_chrome", capabilities__global_keys=keys)
    r = resolve(profile(), {"s1": doc}, lab_host("api_platform"))
    assert r.env is not None
    own = r.env.api_features or {}
    assert {"GlobalPrivacyControlApi": True, "TopicsAPI": False, "XSLT": True}.items() <= own.items()
    assert own["FencedFrames"] is False  # by the browser's feature (emulation.chromium_flags)
    fenced = resolve(profile(), {"s1": snap("android_chrome", capabilities__global_keys={
        **keys, "window": ["HTMLFencedFrameElement"]})}, lab_host("api_platform")).env  # fmt: skip
    assert fenced is not None and (fenced.api_features or {})["FencedFrames"] is True
    flags = emulation.platform_flags(env(**ANDROID, api_features=own), {
        "features": ["api_platform"], "blink_features": {**TABLE, "Android": [*TABLE["Android"], "TopicsAPI"],
                                                         "Linux": [*TABLE["Linux"], "TopicsAPI"]}})  # fmt: skip
    enable, disable = (set(f.split("=", 1)[1].split(",")) for f in flags[:2])
    assert {"GlobalPrivacyControlApi", "XSLT"} <= enable and "TopicsAPI" in disable
    no_xslt = resolve(profile(), {"s1": snap("android_chrome", capabilities__global_keys={**keys, "window": []})},
                      lab_host("api_platform")).env  # fmt: skip
    assert no_xslt is not None and (no_xslt.api_features or {})["XSLT"] is False  # off both ways: a seed cannot add it


def test_the_devices_field_trial_state_holds_against_the_variations_seed() -> None:
    """Google's seed has ForcedOn_GlobalPrivacyControlApi: a session of a device without navigator.globalPrivacyControl
    (an Android tablet's Chrome in desktop mode, a Linux identity) showed it when the feature was in no json5 set to
    switch off; the device's own state is passed both ways, also where the build's set already agrees."""
    linux = env(user_agent="Mozilla/5.0 (X11; Linux x86_64) Chrome/149.0.0.0 Safari/537.36",
                api_features={"GlobalPrivacyControlApi": False, "TopicsAPI": True})  # fmt: skip
    table = {**TABLE, "Linux": [*TABLE["Linux"], "TopicsAPI"]}
    flags = emulation.platform_flags(linux, {"features": ["api_platform"], "blink_features": table})
    assert "--disable-blink-features=GlobalPrivacyControlApi" in flags
    assert "--enable-blink-features=TopicsAPI" in flags
    assert "GlobalPrivacyControlApi" not in emulation.api_set(linux, table, frozenset(["api_platform"]))


def test_without_a_table_or_a_capture_the_rows_say_so() -> None:
    r = resolve(profile(), {"s1": android(web_share=True)}, lab_host("api_platform", table=None))
    row = rows_of(r)["capabilities.apis.platform"]
    assert (row.plan, row.reason, row.accuracy) == ("UNSUPPORTED", NO_API_TABLE, None)
    old = snap("android_chrome", capabilities__apis=None, capabilities__answers=None)  # a 1.1.0 capture
    row = rows_of(resolve(profile(), {"s1": old}, lab_host("api_platform")))["capabilities.answers"]
    assert (row.plan, row.reason) == ("NOT_REQUESTED", NOT_CAPTURED_SC)


def test_without_patch_0040_the_answers_row_names_the_patch() -> None:
    r = resolve(profile(), {"s1": android(web_share=True)}, lab_host())
    apis, answers = rows_of(r)["capabilities.apis.platform"], rows_of(r)["capabilities.answers"]
    assert (apis.plan, apis.mechanism, apis.requested["web_share"]) == ("APPLY", NATIVE, False)  # no service on Linux
    assert (answers.plan, answers.accuracy) == ("UNSUPPORTED", None) and "patch 0040" in answers.reason


def test_a_device_of_another_engine_gets_no_rows() -> None:
    r = resolve(profile(), {"s1": snap("macos_safari_m1")}, lab_host("api_platform"))
    assert not {"capabilities.apis.platform", "capabilities.answers"} & set(rows_of(r))
