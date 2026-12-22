"""HTTP/3 and HTTP/2 of the session's LDS TLS proxy and the UDP of its route, on real traffic
without WebKit: a client behind the route (as WebKit is) speaks HTTP/2 to the proxy, which names its own hop to the
origin (X-LDS-Next-Hop, WebKit patch 0010) and, after the origin's Alt-Svc, sends HTTP/3 with curl-impersonate's
Safari model through the profile's network: this host's UDP on a direct network, the SOCKS5 relay of a proxy that
relays UDP; a network without UDP stays on TCP, and a failed QUIC falls back to it. The route's WebRTC relay answers a
STUN server through the same path (lds.devicelab.webrtc.exit_through).

Needs curl_cffi (the 'tls' extra) and aioquic (the 'dev' extra) for the offline HTTP/3 echo (tests/h3_echo.py)."""

import asyncio
import json
import socket

import pytest

from lds.devicelab import tls, webrtc
from lds.diagnostics import tls_echo
from lds.runtime import tls_proxy
from tests.conftest import allow_local_destinations

aioquic = pytest.importorskip("aioquic", reason="aioquic (the 'dev' extra) runs the HTTP/3 echo")
pytestmark = pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the 'tls' extra) is not installed")
TARGET = "safari270_ios"


@pytest.fixture
def h3echo(monkeypatch, tmp_path):
    from tests.h3_echo import H3Echo

    echo = H3Echo("localhost")
    cert = tmp_path / "echo.pem"
    cert.write_bytes(echo.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))
    yield echo
    echo.close()


def get(route, url, version="v2"):
    """A client behind the route (its TLS ends at the proxy): (leg's HTTP version, X-LDS-Next-Hop, echo's answer)."""
    from curl_cffi import requests as creq
    from curl_cffi.const import CurlHttpVersion

    ver = {"v2": CurlHttpVersion.V2TLS, "v1": CurlHttpVersion.V1_1}[version]
    with creq.Session(proxies={"https": route.url}, verify=str(route.proxy.ca_cert_path), trust_env=False) as s:
        r = s.get(url, timeout=40, http_version=ver)
    assert r.status_code == 200, (r.status_code, r.headers)
    return r.http_version, r.headers.get("x-lds-next-hop"), json.loads(r.text)


def direct_quic(url):
    """curl_cffi's own HTTP/3 of the target, straight to the echo: the model the proxy must send."""
    from curl_cffi import requests as creq
    from curl_cffi.const import CurlHttpVersion

    with creq.Session(impersonate=TARGET, trust_env=False) as s:
        return json.loads(s.get(url, timeout=20, http_version=CurlHttpVersion.V3ONLY).text)


@pytest.fixture
def resolved(monkeypatch):
    """Names this process resolves itself (Python's getaddrinfo: LDS's dialers and resolvers)."""
    seen: list[str] = []
    real = socket.getaddrinfo

    def spy(host, *a, **kw):
        seen.append(host.decode() if isinstance(host, bytes) else str(host))
        return real(host, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", spy)
    return seen


async def network(api, spec):
    r = await api.post("/networks", json=spec)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_http2_to_the_browser_then_http3_after_alt_svc_on_a_direct_network(api, container, h3echo):
    await allow_local_destinations(api)
    route = await tls.open_route(container, {}, TARGET)
    assert isinstance(route, tls.Route) and route.udp_path == tls.UDP_DIRECT and route.proxy.h3, route
    url = f"https://localhost:{h3echo.port}/api/all"
    try:
        first = await asyncio.to_thread(get, route, url)
        second = await asyncio.to_thread(get, route, url)
        legacy = await asyncio.to_thread(get, route, url, "v1")  # an HTTP/1.1 browser leg: the same hop
        expected = await asyncio.to_thread(direct_quic, url)
    finally:
        await route.close()
    assert first[:2] == (3, "h2") and first[2]["http_version"] == "h2"  # HTTP/2 leg; the origin's Alt-Svc learnt
    assert second[:2] == (3, "h3") and second[2]["http_version"] == "h3"  # then HTTP/3 to the origin
    assert legacy[:2] == (2, "h3")
    for echoed in (second[2], expected):  # how the hello is cut into CRYPTO frames is drawn anew for each connection
        assert echoed["tls"]["initial"].pop("crypto_frames")
    assert second[2]["tls"] == expected["tls"] and second[2]["tls"]["ja4"].startswith("q13")  # curl's Safari model
    assert second[2]["http3"]["settings"] == expected["http3"]["settings"]


async def test_http3_goes_through_the_socks5_udp_relay(api, container, lab, monkeypatch, tmp_path, resolved):
    """The origin's name resolves through the proxy (the network's DNS over TCP), its QUIC leaves only from the
    proxy's UDP relay, and this host resolves nothing."""
    from tests.h3_echo import H3Echo

    await lab.start_dns()
    await lab.start_socks5()
    h, p = lab.endpoints["socks5"]
    current = (await api.get("/networks/settings")).json()  # the lab's DNS over TCP, through the proxy
    dns = "{}:{}".format(*lab.endpoints["dns_tcp"])
    body = {**current, "block_local_destinations": False, "stun_fallback_resolvers": [dns]}
    assert (await api.put("/networks/settings", json=body)).status_code == 200
    net = await network(api, {"name": "s5", "kind": "socks5", "proxy": {"host": h, "port": p, "udp_associate": True}})
    echo = H3Echo("lds.test")
    cert = tmp_path / "lds.pem"
    cert.write_bytes(echo.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))
    route = await tls.open_route(container, {"network_id": net}, TARGET)
    assert isinstance(route, tls.Route) and route.udp_path == tls.UDP_RELAY, route
    url = f"https://lds.test:{echo.port}/api/all"
    try:
        await asyncio.to_thread(get, route, url)
        leg, hop, body = await asyncio.to_thread(get, route, url)
    finally:
        await route.close()
        echo.close()
    assert (leg, hop, body["http_version"]) == (3, "h3", "h3")
    relays = set(lab.stats.udp_relay_ports)
    assert echo.udp_peers and {port for _h, port in echo.udp_peers} <= relays  # QUIC came from the relay only
    assert f"lds.test:{echo.port}" in lab.stats.tcp_connects  # the first request went through the proxy's TCP
    assert "lds.test" not in resolved  # neither curl nor LDS resolved the origin on this host


async def test_a_network_without_udp_and_a_failed_quic_stay_on_tcp(api, container, lab, monkeypatch, tmp_path, h3echo):
    await allow_local_destinations(api)
    await lab.start_http_proxy()
    h, p = lab.endpoints["http_proxy"]
    net = await network(api, {"name": "http", "kind": "http", "proxy": {"host": h, "port": p}})
    route = await tls.open_route(container, {"network_id": net}, TARGET)
    assert route.udp_path == "" and not route.proxy.h3 and route.udp is not None and route.udp._open is None
    url = f"https://localhost:{h3echo.port}/api/all"
    try:
        hops = [(await asyncio.to_thread(get, route, url))[1] for _ in range(2)]
    finally:
        await route.close()
    assert hops == ["h2", "h2"] and not h3echo.udp_peers  # no QUIC left this host
    # an origin that advertises HTTP/3 but answers no QUIC: the request falls back to TCP, the origin stays there
    tcp_only = tls_echo.TlsEcho("localhost", alt_svc=True)
    cert = tmp_path / "tcp.pem"
    cert.write_bytes(tcp_only.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))
    route = await tls.open_route(container, {}, TARGET)
    url = f"https://localhost:{tcp_only.port}/api/all"
    try:
        hops = [(await asyncio.to_thread(get, route, url))[1] for _ in range(3)]
        assert not route.proxy.offers_h3(f"localhost:{tcp_only.port}")
    finally:
        await route.close()
        tcp_only.close()
    assert hops == ["h2", "h2", "h2"]


@pytest.mark.parametrize("kind", ["direct", "socks5", "http"])
async def test_the_webrtc_relay_reaches_stun_through_the_profiles_network(api, container, lab, kind):
    """What the session's ICE agents see (the route's LoopbackUdpRelay): a STUN server answers through this host's
    UDP (direct), the SOCKS5 relay (its port), or nothing on a proxy without UDP (resolve only)."""
    await allow_local_destinations(api)
    await lab.start_stun()
    browser = {}
    if kind == "socks5":
        await lab.start_socks5()
        h, p = lab.endpoints["socks5"]
        browser["network_id"] = await network(api, {"name": "s5", "kind": "socks5",
                                                    "proxy": {"host": h, "port": p, "udp_associate": True}})  # fmt: skip
    elif kind == "http":
        await lab.start_http_proxy()
        h, p = lab.endpoints["http_proxy"]
        browser["network_id"] = await network(api, {"name": "http", "kind": "http", "proxy": {"host": h, "port": p}})
    route = await tls.open_route(container, browser, TARGET)
    stun = "{}:{}".format(*lab.endpoints["stun"])
    try:
        assert route.udp_port
        seen = await webrtc.exit_through(route, stun)
    finally:
        await route.close()
    if kind == "http":
        assert seen is None and not lab.stats.stun_from
        return
    assert seen == "127.0.0.1" and lab.stats.stun_from
    if kind == "socks5":
        assert {port for _h, port in lab.stats.stun_from} <= set(lab.stats.udp_relay_ports)
