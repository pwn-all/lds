"""HTTP CONNECT on the TLS proxy: IPv6 destinations keep their address and port."""

import socket

from lds.runtime.tls_proxy import TlsProxy


def test_http_connect_to_an_ipv6_destination_keeps_the_address(tmp_path, monkeypatch):
    seen: list[tuple[str, int]] = []

    def tunnel(_sock, _proxy, host, port, **_kw):
        seen.append((host, port))

    monkeypatch.setattr("lds.runtime.tls_proxy._tunnel", tunnel)
    with TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy:
        with socket.create_connection(proxy.address, timeout=5) as s:
            s.sendall(b"CONNECT [::1]:8443 HTTP/1.1\r\nHost: [::1]:8443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
        with socket.create_connection(proxy.address, timeout=5) as s:
            s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
    assert seen == [("::1", 8443), ("example.com", 443)]
