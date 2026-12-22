"""OS + engine -> curl_cffi impersonate target mapping for the TLS proxy."""

import pytest

from lds.runtime import tls_proxy
from lds.runtime.tls_proxy.profiles import impersonate_for

needs_engine = pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi not installed")


def test_host_identity_is_passthrough():
    assert impersonate_for(os_family="linux", engine="blink", identity="host") is None


def test_macos_safari_maps_to_safari_27():
    assert impersonate_for(os_family="macos", engine="webkit", browser="safari", version="27.2") == "safari270"


def test_ios_webkit_maps_to_an_ios_safari_profile():
    assert impersonate_for(os_family="ios", engine="webkit", browser="safari", version="26.1") == "safari260_ios"
    # iOS Chrome is WebKit under the hood -> still an iOS Safari fingerprint
    assert impersonate_for(os_family="ios", engine="webkit", browser="chrome", version="27.0").endswith("_ios")


def test_android_chrome_uses_an_android_profile():
    assert impersonate_for(os_family="android", engine="blink", browser="chrome", version="157.0") == "chrome131_android"


def test_desktop_chrome_edge_and_macos_chrome():
    assert impersonate_for(os_family="windows", engine="blink", browser="chrome", version="157") == "chrome152"
    assert impersonate_for(os_family="linux", engine="blink", browser="chrome", version="157") == "chrome152"
    assert impersonate_for(os_family="windows", engine="blink", browser="edge", version="120") == "edge101"
    assert impersonate_for(os_family="macos", engine="blink", browser="chrome", version="152") == "chrome152_macos"


def test_engines_other_than_webkit_and_blink_get_no_target():
    # no silent fall-through into the Chrome table for an engine LDS does not run
    assert impersonate_for(os_family="linux", engine="unknown", version="140") is None
    assert impersonate_for(os_family="linux", engine=None, version="140") is None


def test_closest_not_newer_then_newest_then_floor():
    assert impersonate_for(os_family="macos", engine="webkit", version="99") == "safari270"  # newer than catalogue
    assert impersonate_for(os_family="macos", engine="webkit", version="10") == "safari15_5"  # older than all -> floor
    assert impersonate_for(os_family="macos", engine="webkit", version=None) == "safari270"  # unknown -> newest


def test_safari_18_maps_to_the_184_targets():
    # curl_cffi spells them safari184 / safari184_ios (there is no safari18_4)
    assert impersonate_for(os_family="macos", engine="webkit", version="18.6") == "safari184"
    assert impersonate_for(os_family="ios", engine="webkit", version="18.6") == "safari184_ios"


@needs_engine
def test_every_table_entry_is_a_real_curl_cffi_target():
    from curl_cffi.requests import BrowserType

    from lds.runtime.tls_proxy import profiles

    valid = {b.value for b in BrowserType}
    tables = [v for k, v in vars(profiles).items() if k.startswith("_") and k.isupper() and isinstance(v, list)]
    assert len(tables) == 6
    for table in tables:
        for _major, target in table:
            assert target in valid and tls_proxy.supports(target), target
    assert not tls_proxy.supports("safari18_4")


@needs_engine
def test_every_mapped_profile_is_a_real_curl_cffi_target():
    import typing

    from curl_cffi.requests.impersonate import BrowserTypeLiteral

    valid = set(typing.get_args(BrowserTypeLiteral))
    for os_f in ("macos", "ios", "android", "windows", "linux"):
        for eng in ("webkit", "blink"):
            for br in ("safari", "chrome", "edge", None):
                for ver in (None, "10", "27.2", "157.0", "99"):
                    target = impersonate_for(os_family=os_f, engine=eng, browser=br, version=ver)
                    assert target is None or target in valid, (os_f, eng, br, ver, target)


def test_impersonate_for_doc_reads_a_snapshot():
    import json
    from pathlib import Path

    from lds.devicelab.schemas import DeviceSnapshotDoc
    from lds.runtime.tls_proxy.profiles import impersonate_for_doc

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab" / "macos_safari_m1.json"
    doc = DeviceSnapshotDoc.model_validate(json.loads(fixture.read_text()))
    assert impersonate_for_doc(doc) == "safari17_0"  # macOS Safari 17.1
    assert impersonate_for_doc(doc, identity="host") is None


# WebKitGTK's own fetch() through the proxy (libsoup's order and accept-encoding), cross-origin as the capture page's
GTK_FETCH = [("accept", "*/*"), ("origin", "http://127.0.0.1:1"), ("user-agent", "UA"), ("pragma", "no-cache"),
             ("cache-control", "no-cache"), ("accept-encoding", "gzip, deflate, br"), ("accept-language", "ru"),
             ("sec-fetch-dest", "empty"), ("sec-fetch-mode", "cors"), ("sec-fetch-site", "cross-site")]  # fmt: skip


def test_a_safari_fetch_leaves_in_safaris_captured_order_with_cfnetworks_values():
    from lds.runtime.tls_proxy.profiles import SAFARI_ORDERS, header_order, request_headers

    out = request_headers("safari270", GTK_FETCH)
    sent = [(k, v) for k, v in out if v is not None]
    assert [k for k, _ in sent] == SAFARI_ORDERS["macos"][0]  # a MacBook's Safari 27.2 through the echo
    assert dict(sent)["priority"] == "u=3, i" and dict(sent)["accept-encoding"] == "gzip, deflate, br, zstd"
    assert header_order(out) == ",".join(SAFARI_ORDERS["macos"][0])
    ios = [k for k, v in request_headers("safari270_ios", GTK_FETCH) if v is not None]
    assert ios == SAFARI_ORDERS["ios"][0] and ios != SAFARI_ORDERS["macos"][0]
    # Chrome on the same iPhone (WebKit, Apple's TLS) sends fetch() in the Mac's order
    crios = [k for k, v in request_headers("safari270_ios", GTK_FETCH, "ios_chrome") if v is not None]
    assert crios == SAFARI_ORDERS["macos"][0] and crios.index("sec-fetch-dest") < crios.index("cache-control")


def test_a_chrome_on_ios_identity_plans_its_own_header_order():
    from lds.runtime.tls_proxy.profiles import header_order_for

    assert header_order_for("ios", "chrome") == "ios_chrome"
    assert header_order_for("ios", "safari") is None and header_order_for("macos", "chrome") is None


def test_an_uncaptured_set_keeps_the_browsers_order_with_safaris_tail_last():
    from lds.runtime.tls_proxy.profiles import request_headers

    headers = [("referer", "https://a.test/"), *GTK_FETCH]
    sent = [k for k, v in request_headers("safari270", headers) if v is not None]
    assert sent[:1] == ["referer"] and sent[-3:] == ["accept-language", "priority", "accept-encoding"]
    # nothing curl would add on its own: the absent Content-Type stays absent (None), no priority for uncaptured dests
    script = request_headers("safari270", [("accept", "*/*"), ("sec-fetch-dest", "manifest")])
    assert ("content-type", None) in script and not any(k == "priority" for k, _ in script)
    assert ("accept-encoding", None) in script  # the browser sent none: curl must not add its own


def test_safari_image_and_media_requests_match_order_and_priority():
    from lds.runtime.tls_proxy.profiles import SAFARI_MEDIA, SAFARI_SUBRESOURCE, request_headers

    gtk_image = [
        ("accept", "image/webp,image/avif,image/jxl,image/heic,image/heic-sequence,video/*;q=0.8,image/png,image/svg+xml,image/*;q=0.8,*/*;q=0.5"),
        ("user-agent", "Mozilla/5.0"),
        ("accept-encoding", "gzip, deflate, br"),
        ("accept-language", "ru"),
        ("sec-fetch-dest", "image"),
        ("sec-fetch-mode", "no-cors"),
        ("sec-fetch-site", "same-origin"),
    ]
    img_sent = [(k, v) for k, v in request_headers("safari270", gtk_image) if v is not None]
    assert [k for k, _ in img_sent] == SAFARI_SUBRESOURCE
    assert dict(img_sent)["priority"] == "u=5, i"
    assert dict(img_sent)["accept-encoding"] == "gzip, deflate, br, zstd"

    gtk_video = [
        ("accept", "*/*"),
        ("user-agent", "Mozilla/5.0"),
        ("accept-encoding", "identity"),
        ("accept-language", "ru"),
        ("range", "bytes=0-1"),
        ("x-playback-session-id", "12345678-1234-4123-8123-1234567890AB"),
        ("sec-fetch-dest", "video"),
        ("sec-fetch-mode", "no-cors"),
        ("sec-fetch-site", "same-origin"),
    ]
    vid_sent = [(k, v) for k, v in request_headers("safari270", gtk_video) if v is not None]
    assert [k for k, _ in vid_sent] == SAFARI_MEDIA
    assert dict(vid_sent)["priority"] == "u=3, i"
    assert dict(vid_sent)["accept-encoding"] == "identity"


def test_each_kind_of_request_has_safaris_priority_and_order_on_a_mac():
    """Safari 27.3 on a Mac: the priority per destination, and the whole order for its set of names."""
    from lds.runtime.tls_proxy.profiles import request_headers

    def sent(dest: str, mode: str, **more: str) -> tuple[str, str]:
        gtk = {"accept": "*/*", "user-agent": "M", "accept-encoding": "gzip, deflate, br", "accept-language": "ru",
               "sec-fetch-dest": dest, "sec-fetch-mode": mode, "sec-fetch-site": "same-origin"}  # fmt: skip
        gtk |= {k.replace("_", "-"): v for k, v in more.items()}
        out = [(k, v) for k, v in request_headers("safari270", list(gtk.items())) if v is not None]
        return dict(out)["priority"], " ".join(k.removeprefix("sec-fetch-") for k, _ in out[:-3])

    plain = "dest user-agent accept site mode"
    for dest, mode, urgency in (
        ("document", "navigate", 0), ("iframe", "navigate", 0), ("style", "no-cors", 1), ("script", "no-cors", 1),
        ("image", "no-cors", 5), ("worker", "same-origin", 3), ("empty", "cors", 3),
    ):  # fmt: skip
        assert sent(dest, mode) == (f"u={urgency}, i", plain), dest
    cors = "dest user-agent accept site origin mode"
    assert sent("script", "cors", origin="https://a.test") == ("u=1, i", cors)
    assert sent("font", "cors", origin="https://a.test") == ("u=3, i", cors)
    post = {"origin": "https://a.test", "content_type": "application/json"}
    assert sent("empty", "cors", **post) == ("u=3, i", "accept content-type origin site mode user-agent dest")
    beacon = sent("empty", "no-cors", **post, cache_control="max-age=0")
    assert beacon == ("u=7, i", "accept content-type origin site mode user-agent cache-control dest")
    events = sent("empty", "cors", pragma="no-cache", cache_control="no-cache")
    assert events == ("u=3, i", "accept site pragma mode user-agent dest cache-control")


def test_other_models_keep_the_browsers_headers_and_order():
    from lds.runtime.tls_proxy.profiles import request_headers

    out = request_headers("chrome152", GTK_FETCH)
    assert [(k, v) for k, v in out if v is not None] == GTK_FETCH
