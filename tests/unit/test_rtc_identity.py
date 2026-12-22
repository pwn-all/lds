"""Identity selection, actual WebKit direct relay sockets and fallback STUN mappings."""

import asyncio
import errno
import socket
from unittest.mock import Mock

import pytest

from lds.devicelab import engines
from lds.devicelab.resolve import resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.network import udp_relay
from lds.runtime import webkit
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.unit.test_devicelab_engines import docs_of, host, safari_doc

RTC = frozenset({"ice_ports", "safari_rtc", "safari_rtc_codecs", "webrtc"})


@pytest.mark.parametrize("os_name", ["ios", "ipados", "macos"])
@pytest.mark.parametrize("major", [18, 26, 27])
def test_apple_capture(os_name, major):
    doc = safari_doc(**{"platform.os_family": os_name, "browser.version": f"{major}.3"})
    device = engines.webkit_device(docs_of(doc))
    env = webkit.engine_env({}, device=device, features=RTC)
    assert env["LDS_ICE_PORTS"] == "high"
    assert env["LDS_SAFARI_RTC"] == "27"
    assert "LDS_WEBRTC_CODECS" not in env
    assert "LDS_SAFARI_RTC" not in webkit.device_env(device)


@pytest.mark.parametrize("os_version", [18, 26, 27])
def test_crios_uses_safari_rtc(os_version):
    doc = safari_doc(
        **{
            "platform.os_family": "ios",
            "browser.family": "chrome",
            "browser.version": "159",
            "platform.os_version": str(os_version),
        }
    )
    device = engines.webkit_device(docs_of(doc))
    assert device["safari_rtc"] is True
    params = webkit.engine_env({"user_agent": f"iPhone OS {os_version}_3 CriOS/159.0"}, features=RTC)
    assert params["LDS_SAFARI_RTC"] == "27"
    assert params["LDS_ICE_PORTS"] == "high"
    assert "LDS_ICE_PORTS" not in webkit.engine_env({}, features=RTC)
    assert "LDS_SAFARI_RTC" not in webkit.engine_env({"platform": "Linux"}, features=RTC)
    assert webkit.engine_env({"platform": "iPad"}, features={"safari_rtc"})["LDS_SAFARI_RTC"] == "27"


MID = "urn:ietf:params:rtp-hdrext:sdes:mid"


def captured_codecs(av1=True):
    video = [{"mime_type": "video/VP8", "clock_rate": 90000}]
    if av1:
        video.append({"mime_type": "video/AV1", "clock_rate": 90000})
    return {
        "sender.audio": {"codecs": [{"mime_type": "audio/opus", "clock_rate": 48000}], "header_extensions": [MID]},
        "sender.video": {"codecs": video, "header_extensions": []},
        "receiver.audio": {"codecs": [{"mime_type": "audio/PCMU", "clock_rate": 8000}]},
        "receiver.video": {"codecs": video, "header_extensions": [MID]},
    }


def rtc_doc(av1):
    data = safari_doc(**{"platform.os_family": "ios", "browser.version": "27.2"}).model_dump()
    data["observations"].append(
        {
            "category": "capabilities",
            "name": "webrtc_codecs",
            "method": "api",
            "status": "available",
            "source": "",
            "value": captured_codecs(av1),
        }
    )
    return DeviceSnapshotDoc.model_validate(data)


@pytest.mark.parametrize("av1", [False, True])
def test_capture_to_webkit_codec_lists_and_session_report(av1):
    doc = rtc_doc(av1)
    device = engines.session_device(docs_of(doc), {})
    params = webkit.engine_env({}, device=device, features=RTC)
    video = "av1/90000,vp8/90000" if av1 else "vp8/90000"
    assert params["LDS_WEBRTC_CODECS"].splitlines() == [
        "sender.audio=opus/48000",
        f"sender.audio.ext={MID}",
        f"sender.video={video}",
        "sender.video.ext=",
        "receiver.audio=pcmu/8000",
        f"receiver.video={video}",
        f"receiver.video.ext={MID}",
    ]
    assert "LDS_WEBRTC_CODECS" not in webkit.device_env(device, RTC - {"safari_rtc_codecs"})
    r = resolve(LabProfileCreate(name="RTC", source_snapshot_id="s1"), {"s1": doc}, host(webkit_features=RTC))
    key = "capabilities.webrtc_codecs"
    rows = [row for row in r.rows if row.parameter == key]
    assert len(rows) == 1 and rows[0].plan == "APPLY"

    def results(actual):
        report = engines._report(rows, {}, {}, {key: actual}, {"webrtc": True}, features=RTC)
        return {row["parameter"]: row for row in report["rows"]}

    got = results(captured_codecs(False))
    assert got[key]["result"] == "APPLIED"
    missing = key + ".missing_on_host"
    if av1:
        assert got[missing]["result"] == "UNSUPPORTED"
        assert got[missing]["requested"] == ["sender.video av1/90000", "receiver.video av1/90000"]
        assert "rtpav1pay" in got[missing]["reason"] and "rtpav1depay" in got[missing]["reason"]
    else:
        assert missing not in got
        assert results(captured_codecs(True))[key]["result"] == "MISMATCH"
    assert results({})[key]["result"] == "UNSUPPORTED"


def test_capture_keeps_h264_modes_vp9_profiles_and_dtmf_rates():
    assert engines.webrtc_lists(
        {
            "receiver.audio": {
                "codecs": [{"mime_type": "audio/telephone-event", "clock_rate": r} for r in (8000, 48000)]
            },
            "sender.video": {
                "codecs": [
                    {
                        "mime_type": "video/H264",
                        "clock_rate": 90000,
                        "sdp_fmtp_line": "profile-level-id=640C1F;packetization-mode=1",
                    },
                    {"mime_type": "video/VP9", "clock_rate": 90000, "sdp_fmtp_line": "profile-id=2"},
                ]
            },
        }
    ) == {
        "sender.video": ["h264/90000/1/640c", "vp9/90000/2"],
        "receiver.audio": ["telephone-event/48000", "telephone-event/8000"],
    }


def test_av1_that_only_the_later_offer_names_is_the_devices():
    """WebKit lists AV1 once its GPU process has told of the hardware decoder, after a page's first question."""
    vp8 = {"codecs": [{"mime_type": "video/VP8", "clock_rate": 90000}]}
    seen, lines = {"sender.video": vp8, "receiver.video": vp8}, ["m=video 9 X 96 37", "a=rtpmap:96 VP8/90000"]
    assert engines.webrtc_lists(seen, {"sdp": lines}) == {k: ["vp8/90000"] for k in seen}
    offer = {"sdp": [*lines, "a=rtpmap:37 AV1/90000"]}
    assert engines.webrtc_lists(seen, offer) == {k: ["av1/90000", "vp8/90000"] for k in seen}
    assert engines.webrtc_lists({}, offer) == {} and engines.webrtc_lists(seen, {"sdp": None})["sender.video"]


@pytest.mark.parametrize(
    ("platform", "ports"), [("Windows", "high"), ("macOS", "high"), ("Android", "linux"), ("Linux", "linux")]
)
def test_chromium_identity_flags(platform, ports):
    env = BrowserEnvironmentConfig.model_validate({"client_hints": {"platform": platform, "brand": "Google Chrome"}})
    features = frozenset({"ice_ports", "href_translate"})
    assert emulation.native_flags(env, features) == [f"--lds-ice-ports={ports}", "--lds-href-translate"]
    assert not emulation.native_flags(env, frozenset())
    other = BrowserEnvironmentConfig.model_validate({"client_hints": {"platform": platform, "brand": "Chromium"}})
    assert emulation.native_flags(other, features) == [f"--lds-ice-ports={ports}"]


def test_explicit_chrome_brand():
    env = BrowserEnvironmentConfig.model_validate(
        {"client_hints": {"brands": [{"brand": "Google Chrome", "version": "159"}]}}
    )
    assert emulation.native_flags(env, frozenset({"href_translate"})) == ["--lds-href-translate"]


def test_direct_webkit_relay_binds_high_udp_ports():
    sockets = []
    try:
        for _ in range(16):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sockets.append(sock)
            udp_relay._bind_apple_udp(sock)
            assert 49152 <= sock.getsockname()[1] <= 65535
        assert len({s.getsockname()[1] for s in sockets}) == len(sockets)
    finally:
        for sock in sockets:
            sock.close()


def test_random_bind_retries_collision(monkeypatch):
    sock = Mock()
    sock.setsockopt.side_effect = OSError(errno.ENOPROTOOPT, "unsupported")
    sock.bind.side_effect = [OSError(errno.EADDRINUSE, "busy"), None]
    monkeypatch.setattr(udp_relay.secrets, "randbelow", Mock(side_effect=[0, 16383]))
    udp_relay._bind_apple_udp(sock)
    assert [call.args[0][1] for call in sock.bind.call_args_list] == [49152, 65535]


async def test_stun_fallback_preserves_local_port_until_a_mapping_is_known(monkeypatch):
    relay = udp_relay.LoopbackUdpRelay(None, stun=udp_relay.StunPlan(exit_ip="192.0.2.4", delay=0))
    replies = asyncio.Queue()
    monkeypatch.setattr(relay, "_deliver", lambda *args: replies.put_nowait(args[-1]))
    key = ("127.0.0.1", 62345)
    for mapped in [None, 40321]:
        if mapped:
            relay._stun_ports[key] = mapped
        relay._stun(key, "192.0.2.5", 3478, b"", b"x" * 12)
        assert udp_relay._mapped_port(await asyncio.wait_for(replies.get(), 1)) == (mapped or key[1])


def test_lan_address_belongs_to_the_profile():
    """0237: one home address per profile, the same in every session; none without Safari's RTC."""
    have = RTC | {"safari_lan_candidates"}
    first, second = ({"platform": "MacIntel", "noise_seed": seed * 32} for seed in ("ab", "cd"))
    address = webkit.engine_env(first, features=have)["LDS_RTC_LAN_ADDRESS"]
    assert address == webkit.engine_env({**first, "locale": "ru-RU"}, features=have)["LDS_RTC_LAN_ADDRESS"]
    assert address != webkit.engine_env(second, features=have)["LDS_RTC_LAN_ADDRESS"]
    for number in range(300):
        parts = webkit.lan_address({"platform": "iPhone", "number": number}).split(".")
        assert parts[:2] == ["192", "168"] and 0 <= int(parts[2]) <= 255 and 2 <= int(parts[3]) <= 253
    assert "LDS_RTC_LAN_ADDRESS" not in webkit.engine_env(first, features=RTC)
    assert "LDS_RTC_LAN_ADDRESS" not in webkit.engine_env({"platform": "Linux"}, features=have)


@pytest.mark.parametrize(
    ("network", "code"),
    [
        ({}, "webrtc_mdns_host"),
        ({"network_kind": "http"}, "webrtc_mdns_host"),
        ({"network_kind": "socks5", "network_udp": True}, "webrtc_mdns_host"),
        ({"network_kind": "socks5", "network_udp": True, "network_check": {"udp": "web_ports"}}, "webrtc_web_ports"),
    ],
)
def test_the_validator_tells_a_phone_from_a_desktop(network, code):
    """Chrome on Android names the phone's own address, elsewhere an mDNS name (0176)."""
    from lds.schemas.environment import BrowserEnvironmentConfig
    from lds.services.consistency import Context, validate
    from tests.unit.test_raster_arch import ANDROID_UA, WIN_UA

    features = ["udp_relay", "webrtc_mdns_host", "webrtc_mdns_direct", "api_platform"]

    def said(ua, *more):
        ctx = Context(runtime="chromium", isolation="process", build_version="159.0.8154.112",
                      build_patch={"features": [*features, *more]}, **network)  # fmt: skip
        return next(i["message"] for i in validate(BrowserEnvironmentConfig(user_agent=ua), ctx).issues if i["code"] == code)

    phone, desktop, older = said(ANDROID_UA, "android_ice"), said(WIN_UA, "android_ice"), said(ANDROID_UA)
    assert "with a home address made for the profile" in phone and "mDNS" not in phone
    assert "one mDNS host candidate as from Chrome" in desktop and desktop == older
    assert "never an address of this machine" in phone
