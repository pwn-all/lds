"""TLS-rewriting MITM proxy: it rejects non-CONNECT, presents a CA-trusted leaf, re-originates TLS with Safari's
JA3/JA4, and dials the outbound through an upstream proxy. The JA3 checks need curl_cffi and network."""

import contextlib
import json
import os
import socket
import ssl
import urllib.parse

import pytest

from lds.runtime import tls_proxy, webkit
from lds.runtime.tls_proxy import TlsProxy
from lds.runtime.tls_proxy.profiles import impersonate_for
from tests.conftest import no_webkitgtk, webkit_or_fail

SAFARI_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Safari/605.1.15"
# what Safari 27.2 on a Mac sends for a cross-origin fetch with cache: "no-store", in its order
SAFARI_FETCH = ["accept", "sec-fetch-site", "origin", "pragma", "sec-fetch-mode", "user-agent", "sec-fetch-dest",
                "cache-control", "accept-language", "priority", "accept-encoding"]  # fmt: skip

# a TLS echo that answers a request with its ClientHello as JSON (ja3_hash, ja4): LDS_TEST_JA3_URL; without one, the
# JA3 checks skip
JA3_URL = os.environ.get("LDS_TEST_JA3_URL", "")
JA3_HOST = urllib.parse.urlsplit(JA3_URL).hostname or ""
needs_engine = pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the JA3 engine) is not installed")


def _online() -> bool:
    if not JA3_HOST:
        return False
    try:
        socket.create_connection((JA3_HOST, 443), timeout=8).close()
        return True
    except OSError:
        return False


needs_net = pytest.mark.skipif(not _online(), reason="no JA3 echo: set LDS_TEST_JA3_URL, reachable from here")


def test_rejects_a_non_proxy_request(tmp_path):
    # a relative target is not a proxy request (needs CONNECT or an absolute-form URL)
    with TlsProxy(ca_dir=tmp_path) as proxy:
        s = socket.create_connection(proxy.address, timeout=5)
        s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        assert b"400" in s.recv(128)
        s.close()


def test_only_this_users_processes_may_use_the_proxy(tmp_path, monkeypatch):
    # it may front a profile's authenticated upstream: another local user's connection is closed unanswered
    monkeypatch.setattr(tls_proxy, "peer_is_this_user", lambda *_a: False)
    with TlsProxy(ca_dir=tmp_path) as proxy:
        s = socket.create_connection(proxy.address, timeout=5)
        s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        try:
            answer = s.recv(128)
        except ConnectionError:  # Windows resets a socket closed with unread data
            answer = b""
        assert answer == b""
        s.close()


def test_read_chunked_decodes_a_chunked_body():
    from io import BytesIO

    from lds.runtime.tls_proxy import _read_chunked

    assert _read_chunked(BytesIO(b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n")) == b"Wikipedia"


@needs_engine
def test_plain_http_proxy_request_is_served(tmp_path):
    # a non-CONNECT absolute-form request is handled (not 400/405); a dead host proves the plain path runs -> 502
    with TlsProxy(ca_dir=tmp_path) as proxy:
        s = socket.create_connection(proxy.address, timeout=5)
        s.sendall(b"GET http://127.0.0.1:1/ HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        assert b"502" in s.recv(256)
        s.close()


def test_terminates_tls_with_a_ca_trusted_leaf(tmp_path):
    # no engine/network needed: CONNECT, then a client that trusts our CA completes the TLS handshake for the host
    with TlsProxy(ca_dir=tmp_path) as proxy:
        s = socket.create_connection(proxy.address, timeout=5)
        s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        assert b"200" in s.recv(128)
        ctx = ssl.create_default_context(cafile=str(proxy.ca_cert_path))
        with ctx.wrap_socket(s, server_hostname="example.com") as tls:  # verifies our CA + the example.com SAN
            assert tls.getpeercert()["subjectAltName"] == (("DNS", "example.com"),)


@needs_engine
@needs_net
def test_destination_sees_the_safari_fingerprint_through_the_proxy(tmp_path):
    from curl_cffi import requests as creq

    # the client's own TLS (no impersonation) — the fingerprint we are replacing
    direct = creq.get(JA3_URL, timeout=20).json()
    # the Safari fingerprint we expect the destination to see
    safari = creq.get(JA3_URL, impersonate="safari18_0", timeout=20).json()
    with TlsProxy(ca_dir=tmp_path, impersonate="safari18_0") as proxy:
        through = creq.get(
            JA3_URL, proxies={"https": proxy.url, "http": proxy.url}, verify=str(proxy.ca_cert_path), timeout=25
        ).json()
    # through the proxy the destination sees Safari's JA3/JA4 — not the client's own
    assert through["ja3_hash"] == safari["ja3_hash"], (through.get("ja3_hash"), safari.get("ja3_hash"))
    assert through["ja4"] == safari["ja4"]
    assert through["ja3_hash"] != direct["ja3_hash"]


@needs_engine
@needs_net
def test_http2_fingerprint_also_matches_safari(tmp_path):
    # not just the TLS (JA3): the HTTP/2 settings + header order (Akamai fingerprint) also match Safari through the proxy
    from curl_cffi import requests as creq

    url = "https://tls.peet.ws/api/all"
    ref = creq.get(url, impersonate="safari270", timeout=20).json()
    with TlsProxy(ca_dir=tmp_path, impersonate="safari270") as proxy:
        through = creq.get(url, proxies={"https": proxy.url}, verify=str(proxy.ca_cert_path), timeout=25).json()
    assert through["tls"]["ja3_hash"] == ref["tls"]["ja3_hash"]
    assert through["http2"]["akamai_fingerprint_hash"] == ref["http2"]["akamai_fingerprint_hash"]


@needs_engine
def test_outbound_is_dialed_through_the_upstream_proxy(tmp_path):
    # a dead upstream: the request must fail at the upstream (502), proving the outbound is routed through it, not direct
    from curl_cffi import requests as creq

    with TlsProxy(ca_dir=tmp_path, upstream="socks5://127.0.0.1:1") as proxy:
        resp = creq.get(
            "https://example.com/", proxies={"https": proxy.url}, verify=str(proxy.ca_cert_path), timeout=15
        )
    assert resp.status_code == 502
    assert resp.headers.get("X-LDS-TLS-Error")


@pytest.mark.skipif(
    no_webkitgtk() or not (tls_proxy.available() and _online()),
    reason="WebKit, curl_cffi, and network are all required",
)
def test_webkit_traffic_gets_the_safari_fingerprint_through_the_proxy(tmp_path):
    # P0: the WebKit runner routed through the proxy makes the destination see Safari's JA3/JA4, not GnuTLS's
    webkit_or_fail()
    from curl_cffi import requests as creq

    profile = impersonate_for(os_family="macos", engine="webkit", browser="safari", version="27.2")
    reference = creq.get(JA3_URL, impersonate=profile, timeout=20).json()
    with TlsProxy(ca_dir=tmp_path, impersonate=profile) as proxy:
        out = webkit.run(
            {"user_agent": SAFARI_UA, "platform": "MacIntel"},
            JA3_URL,
            script="JSON.stringify(document.documentElement.innerText)",
            proxy=proxy.url,
            trust={JA3_HOST: proxy.leaf_pem(JA3_HOST)},  # the proxy's certificate for this host, nothing else
            settle_ms=2500,
            timeout_ms=45000,
        )
    seen = json.loads(json.loads(out["result"]))  # evaluate returns the JSON-string body
    assert seen["ja3_hash"] == reference["ja3_hash"]
    assert seen["ja4"] == reference["ja4"]


@pytest.mark.skipif(no_webkitgtk() or not tls_proxy.available(), reason="WebKit and curl_cffi are required")
def test_webkits_fetch_reaches_the_origin_with_safaris_headers_in_safaris_order(tmp_path, monkeypatch):
    """The capture page's fetch() of its echo, from a loopback page as a Device Lab verify runs it, reaches the
    echo with the header names of Safari 27.2's own fetch in Safari's order (a MacBook's capture), CFNetwork's
    priority and accept-encoding, and nothing curl-impersonate's navigation model adds; plain http:// is HTTP/1.1."""
    webkit_or_fail()
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from curl_cffi.const import CurlOpt

    from lds.diagnostics.tls_echo import TlsEcho

    echo = TlsEcho(name="echo.test", cors_origins=("https://capture.example",), loopback_origins=True)
    (tmp_path / "echo.pem").write_bytes(echo.cert_pem)
    session = tls_proxy._session

    def to_the_echo(proxy, **kw):  # the proxy's outbound trusts the echo's certificate and finds echo.test here
        s = session(proxy, **kw)
        s.verify = str(tmp_path / "echo.pem")
        s.curl_options[CurlOpt.RESOLVE] = [f"echo.test:{echo.port}:127.0.0.1"]
        return s

    monkeypatch.setattr(tls_proxy, "_session", to_the_echo)
    page = (f"<html><head><meta name='referrer' content='no-referrer'></head><body><script>fetch('https://echo.test:"
            f"{echo.port}/fp', {{cache: 'no-store', mode: 'cors', credentials: 'omit'}}).then(r => r.text())"
            ".then(t => { document.title = 'done'; window.answer = t; })</script></body></html>").encode()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy:
            out = webkit.run({"user_agent": SAFARI_UA, "platform": "MacIntel", "languages": ["ru"]},
                             f"http://127.0.0.1:{server.server_address[1]}/", action="call_async",
                             script="for (let i = 0; i < 100 && !window.answer; i++) await new Promise(r => "
                                    "setTimeout(r, 100)); return window.answer;",
                             proxy=proxy.url, bypass=[f"127.0.0.1:{server.server_address[1]}"],
                             trust={"echo.test": proxy.leaf_pem("echo.test")}, timeout_ms=45000)  # fmt: skip
    finally:
        server.shutdown()
        echo.close()
    got = json.loads(out["result"])
    names = [k for k, _ in got["http2"]["headers"] if not k.startswith(":")]
    assert names == SAFARI_FETCH, names
    sent = dict(got["http2"]["headers"])
    assert sent["priority"] == "u=3, i" and sent["accept-encoding"] == "gzip, deflate, br, zstd"
    assert sent["origin"].startswith("http://127.0.0.1:")


@pytest.mark.skipif(no_webkitgtk() or not tls_proxy.available(), reason="WebKit and curl_cffi are required")
def test_a_webkit_sessions_capture_page_reads_the_echo_through_its_route(tmp_path, monkeypatch):
    """A WebKit session's capture (engines.run_capture, as webkit_verify runs it) with its route and the lab's
    tls_echo_url: nobody hands it a certificate, run_capture allows the route's leaf for the echo's host, so the
    page's fetch() reaches the echo (no 'Load failed' under WebKit's fatal TLS errors) and browser.http_headers is
    observed with Safari's names in Safari's order."""
    import tempfile
    from types import SimpleNamespace

    from curl_cffi.const import CurlOpt

    from lds.devicelab import engines
    from lds.devicelab.tls import Route
    from lds.diagnostics.browser import CAPTURE_PAGE
    from lds.diagnostics.tls_echo import TlsEcho

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    webkit_or_fail()
    echo = TlsEcho(name="echo.test", loopback_origins=True)
    (tmp_path / "echo.pem").write_bytes(echo.cert_pem)
    session = tls_proxy._session

    def to_the_echo(proxy, **kw):  # the proxy's outbound trusts the echo's certificate and finds echo.test here
        s = session(proxy, **kw)
        s.verify = str(tmp_path / "echo.pem")
        s.curl_options[CurlOpt.RESOLVE] = [f"echo.test:{echo.port}:127.0.0.1"]
        return s

    monkeypatch.setattr(tls_proxy, "_session", to_the_echo)
    env = {"user_agent": SAFARI_UA, "platform": "MacIntel", "languages": ["ru"]}
    try:
        with TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy:
            route = Route(SimpleNamespace(port=0), proxy, tempfile.TemporaryDirectory())  # type: ignore[arg-type]
            doc = engines.run_capture(env, {}, (), route=route, echo=f"https://echo.test:{echo.port}/fp",
                                      timeout_ms=120000)  # fmt: skip
    finally:
        echo.close()
    seen = doc.value("browser", "http_headers")
    assert isinstance(seen, dict), doc.obs("browser", "http_headers")
    names = [k for k, _ in seen["headers"] if not k.startswith(":")]
    assert seen["http_version"] == "h2" and names == SAFARI_FETCH, seen


@needs_engine
def test_a_plain_http_request_goes_as_http1_without_an_h2c_upgrade(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append([k.lower() for k in self.headers])
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        with TlsProxy(ca_dir=tmp_path, impersonate="safari270") as proxy:
            s = socket.create_connection(proxy.address, timeout=10)
            s.sendall(f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: */*\r\n"
                      "Sec-Fetch-Dest: document\r\nConnection: close\r\n\r\n".encode())  # fmt: skip
            assert b" 200 " in s.recv(256)
            s.close()
    finally:
        server.shutdown()
    assert seen == [["host", "accept", "sec-fetch-dest"]], seen  # no upgrade, http2-settings, curl's own headers


def test_ws_accept_key_matches_rfc6455():
    from lds.runtime.tls_proxy.websocket import accept_key

    assert accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_ws_read_and_write_frames():
    from io import BytesIO

    from lds.runtime.tls_proxy import websocket

    payload, mask = b"hello ws", b"\x01\x02\x03\x04"
    masked = bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
    frame = bytes([0x81, 0x80 | len(payload)]) + mask + masked  # FIN + text, masked client frame
    assert websocket.read_message(BytesIO(frame)) == (0x1, payload)

    sink = type("S", (), {"buf": bytearray(), "sendall": lambda s, b: s.buf.extend(b)})()
    websocket.write_message(sink, 0x1, b"hi")
    assert bytes(sink.buf) == bytes([0x81, 0x02]) + b"hi"  # FIN + text, unmasked, len 2


@needs_engine
@needs_net
def test_websocket_is_relayed_through_the_proxy(tmp_path):
    from curl_cffi import CurlWsFlag
    from curl_cffi import requests as creq

    with TlsProxy(ca_dir=tmp_path, impersonate="safari270") as proxy:
        # "all" as the proxy's own upstream sessions: curl_cffi picks a proxy by the URL's scheme, so "https" alone
        # leaves wss:// direct (and the test passed without the proxy)
        session = creq.Session(impersonate="safari270", proxies={"all": proxy.url}, verify=str(proxy.ca_cert_path))
        ws = session.ws_connect("wss://echo.websocket.org/")
        ws.recv()  # the echo server's hello banner
        ws.send(b"lds-ping", CurlWsFlag.TEXT)
        echoed, _flag = ws.recv()
        ws.close()
        legs = dict(proxy.legs)
    assert echoed == b"lds-ping" and sum(legs.values()) == 1, legs  # through the proxy's TLS


@needs_engine
@needs_net
def test_large_response_streams_intact_through_the_proxy(tmp_path):
    # a 50 KB body spans multiple chunks: streamed (chunked) and reassembled by the client with the right length
    from curl_cffi import requests as creq

    with TlsProxy(ca_dir=tmp_path, impersonate="safari270") as proxy:
        resp = creq.get(
            "https://httpbin.org/bytes/50000", proxies={"https": proxy.url}, verify=str(proxy.ca_cert_path), timeout=25
        )
    assert resp.status_code == 200
    assert len(resp.content) == 50000


@needs_engine
def test_websocket_goes_to_the_upstream_never_straight_to_the_target(tmp_path):
    # curl_cffi picks a proxy by URL scheme: ws:// and wss:// must reach the upstream too, never the target from here
    import threading

    upstream, target = socket.create_server(("127.0.0.1", 0)), socket.create_server(("127.0.0.1", 0))
    upstream.settimeout(20)
    greeting = []

    def refuse() -> None:  # a stand-in gateway that drops the connection after the SOCKS5 greeting
        with contextlib.suppress(OSError):
            conn, _ = upstream.accept()
            greeting.append(conn.recv(16))
            conn.close()

    threading.Thread(target=refuse, daemon=True).start()
    port = target.getsockname()[1]
    up = f"socks5h://127.0.0.1:{upstream.getsockname()[1]}"
    with TlsProxy(ca_dir=tmp_path, upstream=up, connect_timeout=5) as proxy:
        s = socket.create_connection(proxy.address, timeout=15)
        s.sendall(
            f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n".encode()
            + b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        answer = s.recv(256)
        s.close()
    target.setblocking(False)
    with pytest.raises(BlockingIOError):  # nothing ever connected to the target
        target.accept()
    upstream.close()
    target.close()
    assert answer.startswith(b"HTTP/1.1 502") and b"X-LDS-TLS-Error" in answer, answer
    assert greeting and greeting[0][:1] == b"\x05", greeting  # the upstream got the request (a SOCKS5 greeting)
    assert proxy.last_error


@needs_engine
@pytest.mark.parametrize("partitioned", [False, True])
def test_a_refused_websocket_keeps_the_sites_status(tmp_path, partitioned):
    """The browser hears the site's own refusal, after early hints and without what a page may not send on; its cookies
    only where this proxy keeps them apart by site."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Site(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.wfile.write(b"HTTP/1.1 103 Early Hints\r\nLink: </a.css>; rel=preload\r\n\r\n")
            self.send_response(403, "Not for you")
            self.send_header("Set-Cookie", "a=1; Expires=Fri, 01 Jan 2100 00:00:00 GMT; Path=/")
            self.send_header("Set-Cookie", "b=2; Path=/")
            self.send_header("Content-Length", "6")
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        with TlsProxy(ca_dir=tmp_path) as proxy:
            proxy.partitioned_cookies = partitioned
            s = socket.create_connection(proxy.address, timeout=15)
            s.sendall(
                f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n".encode()
                + b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
            )
            got = b""
            while part := s.recv(4096):
                got += part
            s.close()
    finally:
        server.shutdown()
    status, *fields = got.removesuffix(b"\r\n\r\n").split(b"\r\n")
    assert status == b"HTTP/1.1 403 Not for you", got
    cookies = [f.split(b": ", 1)[1] for f in fields if f.lower().startswith(b"set-cookie")]
    assert cookies == ([b"a=1; Expires=Fri, 01 Jan 2100 00:00:00 GMT; Path=/", b"b=2; Path=/"] if partitioned else [])
    assert b"secret" not in got and b"X-LDS-TLS-Error" not in got, got
