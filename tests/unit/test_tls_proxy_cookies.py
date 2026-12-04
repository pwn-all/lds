"""The LDS TLS proxy re-originates WebKit's requests with curl_cffi: only the browser's own Cookie header leaves it.
A session jar kept every Set-Cookie and added it to requests the browser sent without one (a cross-site XHR, a
blocked third-party cookie): BrowserAudit's same-origin and cookie tests failed 17 times on WebKit sessions
."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

pytest.importorskip("curl_cffi")

from lds.runtime.tls_proxy import _Upstream

SEEN: list[str | None] = []


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        SEEN.append(self.headers.get("Cookie"))
        self.send_response(200)
        self.send_header("Set-Cookie", "sessid=secret; Path=/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


def test_the_proxy_sends_only_the_browsers_cookies():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    proxy = SimpleNamespace(upstream=None, impersonate="safari260", header_order=None, timeout=10, offers_h3=lambda origin: False,
                            learn_alt_svc=lambda origin, value: None)  # fmt: skip
    up = _Upstream(proxy)
    try:
        for headers in ({}, {}, {"cookie": "own=1"}):
            resp, _ = up.fetch("GET", url, headers, b"")
            resp.close()
    finally:
        up.close()
        server.shutdown()
    assert SEEN == [None, None, "own=1"]  # the Set-Cookie of the first answer is never added by the proxy
