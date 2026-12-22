"""Safari's page settings are selected separately from minor release features."""

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values


@pytest.mark.parametrize(
    "base,values,expected",
    [
        (safari_doc, {}, "mac"),
        (iphone_doc, {}, "iphone"),
        (iphone_doc, {"platform.os_family": "ipados", "platform.navigator_platform": "MacIntel"}, "ipad"),
        (iphone_doc, {"platform.user_agent": "Mozilla/5.0 (iPad; CPU OS 27_2 like Mac OS X)"}, "ipad"),
        (iphone_doc, {"browser.family": "chrome", "browser.version": "159", "platform.os_version": "27.2"}, "iphone"),
    ],
)
def test_safari_platform(base, values, expected):
    doc = with_values(base(), **{"browser.version": "27.2", **values})
    device = engines.webkit_device(docs_of(doc))
    assert "safari27" not in device
    assert "LDS_SAFARI_PLATFORM" not in webkit.device_env(device)
    assert webkit.device_env(device, {"safari_platform"})["LDS_SAFARI_PLATFORM"] == expected
    prefs = webkit.device_switches(device)[1]
    assert prefs["TextAreasAreResizable"] is (expected == "mac")
    assert prefs["InlineMediaPlaybackRequiresPlaysInlineAttribute"] is (expected == "iphone")
    assert prefs["MediaDataLoadsAutomatically"] is (expected != "iphone")
    assert prefs["ServiceWorkerInstallEvent"] and prefs["FileSystemHandleSerialization"]
    assert not prefs["CoreMathML"] and not prefs["CSSTextTransformMathAuto"] and not prefs["LegacyWebRTCOfferOptions"]


def test_previous_release_and_stock_keep_platform_defaults():
    for device in ({}, engines.webkit_device(docs_of(safari_doc(**{"browser.version": "26.3"})))):
        assert "safari_platform" not in device
        assert "CoreMathML" not in webkit.device_switches(device)[1]
