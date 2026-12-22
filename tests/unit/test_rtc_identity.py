"""Identity selection, actual WebKit direct relay sockets and fallback STUN mappings."""

import asyncio
import errno
import socket
from unittest.mock import Mock

import pytest

from lds.devicelab import engines
from lds.network import udp_relay
from lds.runtime import webkit
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.unit.test_devicelab_engines import docs_of, safari_doc

RTC = frozenset({"ice_ports", "safari_rtc"})


@pytest.mark.parametrize("os_name", ["ios", "ipados", "macos"])
@pytest.mark.parametrize("major", [26, 27])
def test_apple_capture(os_name, major):
    doc = safari_doc(**{"platform.os_family": os_name, "browser.version": f"{major}.3"})
    device = engines.webkit_device(docs_of(doc))
    env = webkit.engine_env({"user_agent": "Macintosh Version/27.3"}, device=device, features=RTC)
    assert env["LDS_ICE_PORTS"] == "high"
    assert env.get("LDS_SAFARI_RTC") == ("27" if major == 27 else None)
    assert "LDS_SAFARI_RTC" not in webkit.device_env(device)


@pytest.mark.parametrize("os_version", [18, 26, 27])
def test_crios_uses_the_os_version(os_version):
    doc = safari_doc(
        **{
            "platform.os_family": "ios",
            "browser.family": "chrome",
            "browser.version": "159",
            "platform.os_version": str(os_version),
        }
    )
    device = engines.webkit_device(docs_of(doc))
    assert device["safari_rtc"] is (os_version == 27)
    params = webkit.engine_env({"user_agent": f"iPhone OS {os_version}_3 CriOS/159.0"}, features=RTC)
    assert params.get("LDS_SAFARI_RTC") == ("27" if os_version == 27 else None)
    assert params["LDS_ICE_PORTS"] == "high"
    assert "LDS_ICE_PORTS" not in webkit.engine_env({}, features=RTC)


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
