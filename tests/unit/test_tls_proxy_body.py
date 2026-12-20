"""The TLS proxy forwards the origin's response body (HTTP/1.1 and HTTP/2 to the browser)."""

import json

import pytest

from lds.diagnostics.tls_echo import TlsEcho
from lds.runtime import tls_proxy
from lds.runtime.tls_proxy import TlsProxy

pytestmark = pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the 'tls' extra) is not installed")


def test_proxy_forwards_the_origin_body(tmp_path, monkeypatch):
    from curl_cffi import requests as creq
    from curl_cffi.const import CurlHttpVersion

    echo = TlsEcho("localhost")
    cert = tmp_path / "echo.pem"
    cert.write_bytes(echo.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))
    url = f"https://localhost:{echo.port}/api/all"
    try:
        with (
            TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy,
            creq.Session(proxies={"https": proxy.url}, verify=str(proxy.ca_cert_path), trust_env=False) as s,
        ):
            h2 = s.get(url, timeout=20, http_version=CurlHttpVersion.V2TLS)
            h1 = s.get(url, timeout=20, http_version=CurlHttpVersion.V1_1)
        assert h2.status_code == 200 and h1.status_code == 200
        seen_h2, seen_h1 = json.loads(h2.text), json.loads(h1.text)
        assert seen_h2["http_version"] == "h2" and seen_h2["tls"]["ja4"]
        assert seen_h1["tls"]["ja4"] == seen_h2["tls"]["ja4"]
        assert echo.requests == 2
    finally:
        echo.close()
