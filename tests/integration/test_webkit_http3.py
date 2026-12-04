"""HTTP/3 of WebKit sessions on the LDS WebKitGTK: WebKit speaks HTTP/2 to the session's TLS proxy,
which sends HTTP/3 with curl-impersonate's Safari model to an origin that advertised it (Alt-Svc), and the page's
nextHopProtocol is that hop (patch 0010): h2 for the navigation, h3 for the next requests, the X-LDS-Next-Hop header
never visible to the page.

Runs as lds with the LDS WebKitGTK prefix (LDS_WEBKIT_PREFIX), curl_cffi (the 'tls' extra) and aioquic (the 'dev'
extra, tests/h3_echo.py)."""

import asyncio
import json

import pytest

from lds.devicelab import tls
from lds.runtime import tls_proxy, webkit
from tests.conftest import LOOPBACK_NAME, allow_local_destinations, no_webkitgtk, webkit_or_fail

pytest.importorskip("aioquic", reason="aioquic (the 'dev' extra) runs the HTTP/3 echo")
pytestmark = [
    pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host"),
    pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the 'tls' extra) is not installed"),
]
PAGE = """const url = location.href;
const a = await (await fetch(url + '?a')).json();
const r = await fetch(url + '?b');
const b = await r.json();
const hop = (q) => performance.getEntriesByType('resource').find((e) => e.name.endsWith(q))?.nextHopProtocol;
return JSON.stringify({navigation: performance.getEntriesByType('navigation')[0].nextHopProtocol,
  a: [hop('?a'), a.http_version], b: [hop('?b'), b.http_version, b.tls.ja4], header: r.headers.get('x-lds-next-hop')});"""


async def test_next_hop_protocol_is_the_proxys_hop_to_the_origin(api, container, monkeypatch, tmp_path):
    from tests.h3_echo import H3Echo

    webkit_or_fail()
    await allow_local_destinations(api)
    echo = H3Echo(LOOPBACK_NAME)
    cert = tmp_path / "echo.pem"
    cert.write_bytes(echo.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))  # the proxy (this process) trusts the echo
    route = await tls.open_route(container, {}, "safari270_ios")
    url = f"https://{LOOPBACK_NAME}:{echo.port}/api/all"
    try:
        out = await asyncio.to_thread(webkit.run, {}, url, action="call_async", script=PAGE, proxy=route.url,
                                      trust=route.trust(url), timeout_ms=40000)  # fmt: skip
        legs = dict(route.proxy.legs)
    finally:
        await route.close()
        echo.close()
    assert legs.get("h2") and not legs.get("http/1.1"), legs  # WebKit spoke HTTP/2 to the proxy
    seen = json.loads(out["result"])
    assert seen["navigation"] == "h2", seen  # the first request: over TCP, which taught the proxy the Alt-Svc
    assert seen["a"] == ["h3", "h3"] and seen["b"][:2] == ["h3", "h3"], seen  # then HTTP/3 to the origin
    assert seen["b"][2].startswith("q13") and seen["header"] is None, seen  # curl's QUIC model; the header is gone
