"""Unit tests for Safari WebKitGTK patches 0117-0123 backend wiring, version gating, and locale resolution."""

from __future__ import annotations

import copy
from pathlib import Path

from lds.devicelab import engines
from lds.devicelab.schemas import DeviceSnapshotDoc
from lds.runtime import webkit
from lds.runtime.webkit.runner import _posix_locale_env
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc

PATCHES_DIR = Path(__file__).resolve().parents[2] / "native" / "webkit" / "patches"


def _with(base: DeviceSnapshotDoc, updates: dict) -> DeviceSnapshotDoc:
    d = copy.deepcopy(base)
    seen = set()
    for obs in d.observations:
        key = (obs.category, obs.name)
        if key in updates:
            obs.value, obs.status = updates[key], "available"
            seen.add(key)
    template = d.observations[0]
    for (cat, name), val in updates.items():
        if (cat, name) not in seen:
            d.observations.append(template.model_copy(update={"category": cat, "name": name, "value": val, "status": "available"}))
    return d


def _doc_with_version(
    base: DeviceSnapshotDoc,
    *,
    version: str,
    ua: str | None = None,
    family: str | None = None,
    os_ver: str | None = None,
) -> DeviceSnapshotDoc:
    updates = {("browser", "version"): version}
    if ua is not None:
        updates[("platform", "user_agent")] = ua
    if family is not None:
        updates[("browser", "family")] = family
    if os_ver is not None:
        updates[("platform", "os_version")] = os_ver
    return _with(base, updates)


def test_safari_27_engine_output_sets_all_part_b_keys():
    doc = _doc_with_version(
        safari_doc(),
        version="27.3",
        ua="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.3 Safari/605.1.15",
    )
    out = engines.engine_output(docs_of(doc))
    assert out["image_encoder"] == "safari"
    assert out["canvas_color_space"] is True
    assert out["image_decoders"] == "heif,tiff"
    assert out["media_requests"] == "safari"
    assert out["hyphenation"] == "safari"
    assert out["media_capabilities"] == "safari"
    assert out["webrtc_h265"] is True
    assert out["webrtc_vp9_profile2"] is True


def _answers(rows: dict[str, tuple[bool, bool, bool]]) -> dict:
    return {f'video/mp4; codecs="{c}"': dict(zip(("supported", "smooth", "power_efficient"), v, strict=True)) for c, v in rows.items()}


def test_media_answers_are_the_devices_own():
    """0123's grid: the captured one, else Safari's by the kind of device; files from the older question."""
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Mobile/15E148 Safari/604.1"
    phone = _doc_with_version(iphone_doc(), version="27.2", ua=ua)
    files = _answers({"hvc1.1.6.L93.B0": (True, False, True), "av01.0.05M.08": (False, False, False), "avc1.640028": (True, True, True)})
    phone.observations = [o for o in phone.observations if o.name not in ("media_decoding", "media_grid")]
    phone.observations.append(phone.observations[0].model_copy(update={"category": "capabilities", "name": "media_decoding", "value": files}))
    grid = engines.engine_output(docs_of(phone))["media_grid"]
    assert (grid["file/hevc"], grid["file/av1"], grid["file/h264"]) == ("e" * 8, "-" * 8, "E" * 8)
    assert (grid["decode/hevc"], grid["decode/hevc_10"], grid["decode/h264"]) == ("e" * 8, "e" * 8, "E" * 8)  # an iPhone's
    mac = _doc_with_version(safari_doc(), version="27.3", ua=ua.replace("iPhone; CPU iPhone OS 18_7 like Mac OS X", "Macintosh"))
    assert engines.engine_output(docs_of(mac))["media_grid"]["decode/hevc"] == "E" * 8
    sizes = ["1280x720x30", "1920x1080x60", "2560x1440x60", "3840x2160x30", "3840x2160x60", "3840x2160x120", "7680x4320x30", "7680x4320x60"]
    own = {"sizes": sizes, "decode": {"dovi": "sSe " * 7 + "-", "vp9": "- " * 7 + "s"}, "encode_webrtc": {"h264": "s " * 7 + "sS"}, "hw_decode": {"h264": "1" * 8}}
    phone.observations.append(phone.observations[0].model_copy(update={"category": "capabilities", "name": "media_grid", "value": own}))
    grid = engines.engine_output(docs_of(phone))["media_grid"]
    assert {k: v for k, v in grid.items() if not k.startswith("file/")} == {
        "decode/dovi": "EEEEEEE-", "decode/vp9": "-------s", "encode_webrtc/h264": "sssssssS",
    }  # fmt: skip
    env = webkit.device_env({"media_grid": grid}, {"safari_media_capabilities"})
    assert "decode/dovi=EEEEEEE-,decode/vp9=-------s,encode_webrtc/h264=sssssssS,file/av1=--------" in env["LDS_MEDIA_GRID"]
    assert "LDS_MEDIA_GRID" not in webkit.device_env({"media_grid": grid}, set())  # an engine without the patch


def test_older_safari_identities_are_version_gated():
    # Safari 16.6: has Display P3 canvas and TIFF, no HEIC Accept/decoding, no Safari 17+ VP9 profile 2 / MediaCapabilities
    doc16 = _doc_with_version(
        safari_doc(),
        version="16.6",
        ua="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Safari/605.1.15",
    )
    out16 = engines.engine_output(docs_of(doc16))
    assert out16["image_decoders"] == "tiff"
    assert out16.get("canvas_color_space") is True
    assert "media_capabilities" not in out16
    assert (out16["webrtc_h265"], out16["webrtc_vp9_profile2"]) == (True, False)

    # Safari 15.1: predates Display P3 canvas colorSpace (15.2)
    doc15 = _doc_with_version(
        safari_doc(),
        version="15.1",
        ua="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.1 Safari/605.1.15",
    )
    out15 = engines.engine_output(docs_of(doc15))
    assert "canvas_color_space" not in out15
    assert out15["image_decoders"] == "tiff"


def test_chrome_on_ios_version_gates_by_ios_version_not_chrome_major():
    crios16 = _doc_with_version(
        iphone_doc(),
        version="158.0.0.0",
        family="chrome",
        os_ver="16.5",
        ua="Mozilla/5.0 (iPhone; CPU iPhone OS 16_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/158.0 Mobile/15E148 Safari/604.1",
    )
    out16 = engines.engine_output(docs_of(crios16))
    assert out16["image_decoders"] == "tiff"
    assert "media_capabilities" not in out16

    crios27 = _doc_with_version(
        iphone_doc(),
        version="158.0.0.0",
        family="chrome",
        os_ver="27.3",
        ua="Mozilla/5.0 (iPhone; CPU iPhone OS 27_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/158.0 Mobile/15E148 Safari/604.1",
    )
    out27 = engines.engine_output(docs_of(crios27))
    assert out27["image_decoders"] == "heif,tiff"
    assert out27["media_capabilities"] == "safari"
    assert out27["canvas_color_space"] is True


def test_ipad_browser_with_a_desktop_user_agent_is_dated_by_its_window():
    ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/159 Version/27.3 Safari/605.1.15"
    ipad = _doc_with_version(iphone_doc(), version="159.0.0.0", family="chrome", os_ver="10.15.7", ua=ua)
    ipad = _with(ipad, {("platform", "os_family"): "ipados"})
    for names, release in (
        (None, (0, 0)), (["Object"], (0, 0)), (["Navigation"], (27, 2)), (["DisposableStack", "Navigation"], (27, 3)),
    ):  # fmt: skip
        doc = ipad if names is None else _with(ipad, {("capabilities", "global_keys"): {"window": names}})
        assert engines._safari_version(doc) == release
        out = engines.engine_output(docs_of(doc))
        assert (out["image_decoders"], out["media_capabilities"]) == ("heif,tiff", "safari")


def test_interface_table_without_the_windows_row_only_adds_constructors():
    table = {name: ["", "", ""] for name in ("Object", "Window", "TouchEvent", "ManagedMediaSource")}
    doc = _with(iphone_doc(), {("browser", "interfaces"): table})
    lists = engines._webkit_lists(doc, {})
    assert "window" not in lists and lists["constructors"] >= set(table)


def test_webrtc_codecs_follow_the_release_and_default_to_a_current_safari():
    _, prefs = webkit.device_switches({"webrtc_h265": True, "webrtc_vp9_profile2": False})
    assert (prefs["WebRTCH265Codec"], prefs["WebRTCVP9Profile2Codec"]) == (True, False)
    _, prefs = webkit.device_switches({})
    assert not {"WebRTCH265Codec", "WebRTCVP9Profile2Codec"} & set(prefs)  # _launch fills them in


def test_device_env_and_switches_require_manifest_features(monkeypatch, tmp_path):
    monkeypatch.setattr(webkit, "prefix", lambda: tmp_path)
    device = {
        "image_encoder": "safari",
        "canvas_color_space": True,
        "image_decoders": "heif,tiff",
        "media_requests": "safari",
        "hyphenation": "safari",
        "media_capabilities": "safari",
        "webrtc_h265": True,
        "webrtc_vp9_profile2": True,
    }
    # Without the new features in the prefix manifest, no new env vars or CanvasColorSpace pref are emitted
    env_old = webkit.engine_env({"locale": "ru"}, device=device, features=())
    assert "LDS_IMAGE_ENCODER" not in env_old
    assert "LDS_IMAGE_DECODERS" not in env_old
    assert "LDS_MEDIA_REQUESTS" not in env_old
    assert "LDS_UI_LOCALE" not in env_old
    assert "LDS_HYPHENATION_DIR" not in env_old
    assert "LDS_MEDIA_CAPABILITIES" not in env_old
    _, prefs_old = webkit.device_switches(device, have=())
    assert "CanvasColorSpace" not in prefs_old
    assert prefs_old["WebRTCH265Codec"] is True
    assert prefs_old["WebRTCVP9Profile2Codec"] is True

    # With all new features in the manifest, all env vars and CanvasColorSpace pref are active
    all_feats = (
        "safari_image_encoder",
        "canvas_color_space",
        "extra_image_decoders",
        "safari_media_requests",
        "safari_ui_strings",
        "safari_hyphenation",
        "safari_media_capabilities",
    )
    env_new = webkit.engine_env({"locale": "ru"}, device=device, features=all_feats)
    assert env_new["LDS_IMAGE_ENCODER"] == "safari"
    assert env_new["LDS_IMAGE_DECODERS"] == "heif,tiff"
    assert env_new["LDS_MEDIA_REQUESTS"] == "safari"
    assert env_new["LDS_UI_LOCALE"] == "ru"
    assert env_new["LDS_HYPHENATION_DIR"] == str(tmp_path / "share" / "hyphen")  # never this host's own
    assert env_new["LDS_HYPHENATION_LOCALES"] == webkit.SAFARI_HYPHENATION_LOCALES
    assert env_new["LDS_MEDIA_CAPABILITIES"] == "safari"
    _, prefs_new = webkit.device_switches(device, have=all_feats)
    assert prefs_new["CanvasColorSpace"] is True


def test_runner_posix_locale_env_normalizes_language_only_tags():
    lc_ru, lang_ru = _posix_locale_env("ru")
    assert lc_ru.endswith(".UTF-8") and lc_ru != "ru.UTF-8"
    assert lang_ru == "ru_RU:ru"

    lc_en, lang_en = _posix_locale_env("en-GB")
    assert lc_en.endswith(".UTF-8")
    assert lang_en == "en_GB:en"

    lc_zh, lang_zh = _posix_locale_env("zh-Hant")
    assert lc_zh.endswith(".UTF-8")
    assert lang_zh == "zh_TW:zh"


def test_part_b_patches_exist_and_declare_expected_features():
    expected = {
        "0117-lds-safari-encoded-images.patch": "safari_image_encoder",
        "0118-lds-canvas-color-space.patch": "canvas_color_space",
        "0119-lds-image-decoders.patch": "extra_image_decoders",
        "0120-lds-media-http-requests.patch": "safari_media_requests",
        "0121-lds-localized-strings.patch": "safari_ui_strings",
        "0122-lds-hyphenation.patch": "safari_hyphenation",
        "0123-lds-media-capabilities.patch": "safari_media_capabilities",
    }
    for name, feat in expected.items():
        text = (PATCHES_DIR / name).read_text(encoding="utf-8")
        assert f"LDS-Features: {feat}" in text, name
